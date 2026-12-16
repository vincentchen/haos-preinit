#!/usr/bin/env python3
"""Finish the first boot of a Home Assistant OS image.

Waits for Home Assistant Core, completes onboarding, loads the add-on store,
applies pending Core / Supervisor updates, and prints a summary. Uses only the
standard library so it can run straight on a GitHub Actions runner.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CLIENT_ID = "http://homeassistant.local:8123/"
PID_FILE = None


def log(*args):
    print(time.strftime("[%H:%M:%S]"), *args, flush=True)


def ensure_qemu_alive():
    if not PID_FILE:
        return
    try:
        pid = int(open(PID_FILE).read().strip())
        os.kill(pid, 0)
    except (OSError, ValueError):
        raise SystemExit("QEMU is no longer running; aborting")


class ApiError(Exception):
    def __init__(self, status, body):
        super().__init__(f"HTTP {status}: {body[:400]!r}")
        self.status = status
        self.body = body


class Api:
    def __init__(self, base, token=None):
        self.base = base.rstrip("/")
        self.token = token
        self.refresh_token = None

    def _call(self, method, path, data=None, form=False, timeout=60):
        url = self.base + path
        headers = {}
        body = None
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def request(self, method, path, data=None, form=False, expect=(200,)):
        status, raw = self._call(method, path, data=data, form=form)
        if status in (401, 403) and self.refresh_token:
            if self._refresh():
                status, raw = self._call(method, path, data=data, form=form)
        if status not in expect:
            raise ApiError(status, raw.decode("utf-8", "replace"))
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return {"_raw": raw.decode("utf-8", "replace")}

    def _refresh(self):
        status, raw = self._call(
            "POST",
            "/auth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
                "client_id": CLIENT_ID,
            },
            form=True,
        )
        if status != 200:
            return False
        payload = json.loads(raw)
        self.token = payload["access_token"]
        self.refresh_token = payload.get("refresh_token", self.refresh_token)
        return True


def payload(resp):
    if isinstance(resp, dict) and "data" in resp:
        return resp["data"]
    return resp


def guest_diagnostics():
    """Print guest-side state through the QEMU guest agent (best effort)."""
    def run(cmd):
        import qga  # noqa: PLC0415

        client = qga.Client()
        try:
            return client.run(cmd, timeout=60)
        finally:
            client.close()

    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        print("--- containers ---", flush=True)
        print(run("docker ps --format '{{.Names}} {{.Image}} {{.Status}}'"), flush=True)
        print("--- supervisor ---", flush=True)
        print(run("journalctl -u hassio-supervisor -n 15 --no-pager | tail -10"), flush=True)
    except Exception as exc:  # noqa: BLE001 - diagnostics must never break the run
        print(f"(guest diagnostics unavailable: {exc})", flush=True)


def wait_for(desc, fn, timeout, interval=10):
    start = time.time()
    last = None
    last_diag = time.time()
    while time.time() - start < timeout:
        ensure_qemu_alive()
        if time.time() - last_diag > 600:
            last_diag = time.time()
            log(f"still waiting for {desc}, collecting guest diagnostics")
            guest_diagnostics()
        try:
            result = fn()
            if result:
                log(f"OK  {desc}")
                return result
        except ApiError as exc:
            last = exc
            if exc.status not in (400, 404, 409, 500, 502, 503, 504):
                log(f"    {desc}: {exc}")
        except Exception as exc:  # noqa: BLE001 - network hiccups are expected
            last = exc
        log(f"    waiting for {desc} ...")
        time.sleep(interval)
    raise SystemExit(f"TIMEOUT waiting for {desc} (last: {last})")


def discover_api(candidates, timeout):
    """Find the Home Assistant API.

    Since 2026.12 Core serves on its active port and answers 307 redirects on
    the legacy 8123 port until onboarding completes, so the port that really
    hosts the API is probed with /api/onboarding: it needs no auth and only
    Home Assistant answers it with a JSON list of onboarding steps.
    """

    def probe():
        for base in candidates:
            api = Api(base)
            try:
                status, raw = api._call("GET", "/api/onboarding", timeout=10)
            except Exception as exc:  # noqa: BLE001 - port may not be reachable yet
                log(f"    {base}: {exc}")
                continue
            if status == 200:
                try:
                    steps = json.loads(raw)
                except json.JSONDecodeError:
                    steps = None
                if isinstance(steps, list) and any(isinstance(s, dict) and "step" in s for s in steps):
                    api_status, _ = api._call("GET", "/api/", timeout=10)
                    log(f"Home Assistant API on {base} (api status {api_status}, onboarding {steps})")
                    return api
            log(f"    {base}: HTTP {status}")
        return False

    return wait_for("Home Assistant Core API", probe, timeout)


def complete_onboarding(api, name, username, password, language):
    """Create the owner account, then finish the remaining onboarding steps.

    Only the user step is unauthenticated; core_config, analytics and
    integration require the owner token, so the auth code is exchanged first.
    """
    resp = api.request(
        "POST",
        "/api/onboarding/users",
        data={
            "client_id": CLIENT_ID,
            "name": name,
            "username": username,
            "password": password,
            "language": language,
        },
    )
    auth_code = resp.get("auth_code")
    if not auth_code:
        raise SystemExit(f"onboarding did not return an auth code: {resp}")
    log(f"owner account created: {username}")

    status, raw = api._call(
        "POST",
        "/auth/token",
        data={
            "grant_type": "authorization_code",
            "code": auth_code,
            "client_id": CLIENT_ID,
        },
        form=True,
    )
    if status != 200:
        raise SystemExit(f"token exchange failed: {status} {raw[:300]!r}")
    tokens = json.loads(raw)
    api.token = tokens["access_token"]
    api.refresh_token = tokens.get("refresh_token")
    log("authenticated as owner")

    steps = [
        ("core_config", {}),
        ("analytics", {}),
        ("integration", {"client_id": CLIENT_ID, "redirect_uri": CLIENT_ID}),
    ]
    for step, body in steps:
        try:
            api.request("POST", f"/api/onboarding/{step}", data=body)
            log(f"onboarding step done: {step}")
        except ApiError as exc:
            if exc.status in (400, 403):
                log(f"onboarding step {step} skipped: {exc.body[:120]!r}")
            else:
                raise

    remaining = api.request("GET", "/api/onboarding")
    log(f"onboarding status: {remaining}")
    return True


def wait_core_running(api, timeout):
    def probe():
        status, raw = api._call("GET", "/api/config")
        if status == 401:
            api._refresh()
        if status != 200:
            return False
        state = json.loads(raw).get("state")
        return state == "RUNNING"

    wait_for("Home Assistant Core state RUNNING", probe, timeout)

    def entities():
        return len(api.request("GET", "/api/states")) >= 5

    wait_for("core entity registry populated", entities, timeout)


def wait_core_settled(api, timeout):
    """Give the recorder and integration setup a moment to finish."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            states = api.request("GET", "/api/states")
        except ApiError:
            time.sleep(10)
            continue
        if len(states) >= 10:
            log(f"core settled with {len(states)} entities")
            return len(states)
        time.sleep(10)
    log("core settle wait ended without reaching 10 entities")


def ha_cli(cmd, timeout=600):
    """Run an `ha` CLI command inside the guest through the QEMU guest agent."""
    import qga  # noqa: PLC0415

    client = qga.Client()
    try:
        return client.run(f"ha {cmd}", timeout=timeout)
    finally:
        client.close()


def ha_json(cmd, timeout=600):
    """Run `ha ... --raw-json` and parse the JSON object it prints."""
    out = ha_cli(f"{cmd} --raw-json", timeout=timeout)
    start = out.find("{")
    if start == -1:
        raise RuntimeError(f"no JSON from 'ha {cmd}': {out[:300]!r}")
    try:
        return json.loads(out[start:])
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        obj, _ = decoder.raw_decode(out[start:])
        return obj


def ha_data(cmd, timeout=600):
    resp = ha_json(cmd, timeout=timeout)
    return resp.get("data", resp) if isinstance(resp, dict) else resp


def wait_cli(desc, fn, timeout, interval=15):
    start = time.time()
    last = None
    while time.time() - start < timeout:
        ensure_qemu_alive()
        try:
            result = fn()
            if result:
                log(f"OK  {desc}")
                return result
        except Exception as exc:  # noqa: BLE001 - the supervisor restarts during updates
            last = exc
        time.sleep(interval)
    raise SystemExit(f"TIMEOUT waiting for {desc} (last: {last})")


def update_supervisor(timeout):
    info = ha_data("supervisor info")
    log(f"supervisor {info.get('version')} (update_available={info.get('update_available')})")
    if not info.get("update_available"):
        return info.get("version")
    latest = info.get("version_latest")
    log(f"updating supervisor to {latest}")
    ha_cli("supervisor update", timeout=1200)
    wait_cli(f"supervisor {latest}", lambda: ha_data("supervisor info").get("version") == latest, timeout)
    return latest


def update_core(api, timeout):
    info = ha_data("core info")
    log(f"core {info.get('version')} (update_available={info.get('update_available')})")
    if not info.get("update_available"):
        return info.get("version")
    latest = info.get("version_latest")
    log(f"updating core to {latest}")

    def updated():
        if ha_data("core info").get("version") != latest:
            return False
        status, raw = api._call("GET", "/api/config")
        return status == 200 and json.loads(raw).get("state") == "RUNNING"

    ha_cli("core update", timeout=1800)
    wait_cli(f"core {latest} running", updated, timeout, interval=20)
    return latest


def load_addon_store(timeout):
    log("reloading add-on store")
    ha_cli("store reload", timeout=1200)

    def store_loaded():
        data = ha_data("store addons")
        addons = data.get("addons") if isinstance(data, dict) else data
        if addons:
            log(f"add-on store: {len(addons)} add-ons available")
        return addons if addons else False

    return wait_cli("add-on store metadata", store_loaded, timeout)


def addon_count():
    data = ha_data("store addons")
    addons = data.get("addons") if isinstance(data, dict) else data
    return len(addons or [])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--base",
        action="append",
        default=None,
        help="API base URL to probe, repeatable (default: 8123 and the mapped active port)",
    )
    parser.add_argument("--username", default="homeassistant")
    parser.add_argument("--password", default="homeassistant")
    parser.add_argument("--name", default="Home Assistant")
    parser.add_argument("--language", default="zh-Hans")
    parser.add_argument("--core-timeout", type=int, default=1800)
    parser.add_argument("--update-timeout", type=int, default=2400)
    parser.add_argument("--qemu-pid-file", default=None)
    args = parser.parse_args()

    global PID_FILE
    PID_FILE = args.qemu_pid_file

    candidates = args.base or ["http://127.0.0.1:8123", "http://127.0.0.1:8124"]
    api = discover_api(candidates, args.core_timeout)
    complete_onboarding(api, args.name, args.username, args.password, args.language)
    wait_core_running(api, args.core_timeout)
    wait_core_settled(api, 600)
    core_version = update_core(api, args.update_timeout)
    supervisor_version = update_supervisor(args.update_timeout)
    load_addon_store(args.update_timeout)

    core = ha_data("core info")
    sup = ha_data("supervisor info")
    os_ = ha_data("os info")
    log("=== summary ===")
    log(f"core       : {core.get('version')} (latest {core.get('version_latest')}, set {core_version})")
    log(f"supervisor : {sup.get('version')} (set {supervisor_version})")
    log(f"os         : {os_.get('version')} (latest {os_.get('version_latest')})")
    log(f"add-ons    : {addon_count()}")
    log(f"owner      : {args.username} (password as given at dispatch)")
    if os_.get("update_available"):
        log("note: an OS update is pending; it is left for the user since it reboots the VM")


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        print(f"API error: {exc}", file=sys.stderr)
        sys.exit(1)
