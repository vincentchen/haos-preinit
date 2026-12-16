#!/usr/bin/env python3
"""Tiny QEMU guest agent client used for diagnostics and shutdown."""
import base64
import json
import socket
import sys
import time

SOCK = "/tmp/qga.sock"


def call(payload, timeout=15):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(SOCK)
        sock.sendall((json.dumps(payload) + "\n").encode())
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode("utf-8", "replace").strip() or "{}")


def run(cmd, timeout=60):
    resp = call({"execute": "guest-exec", "arguments": {"path": "/bin/sh", "arg": ["-c", cmd], "capture-output": True}})
    pid = resp.get("return", {}).get("pid")
    if not pid:
        return f"guest-exec failed: {resp}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = call({"execute": "guest-exec-status", "arguments": {"pid": pid}}).get("return", {})
        if status.get("exitcode") is not None or status.get("signal"):
            out = base64.b64decode(status.get("out-data") or "").decode("utf-8", "replace")
            err = base64.b64decode(status.get("err-data") or "").decode("utf-8", "replace")
            return f"exit={status.get('exitcode')} signal={status.get('signal')}\n{out}{err}"
        time.sleep(1)
    return f"guest-exec {pid} timed out"


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    if sys.argv[1] == "ping":
        print(call({"execute": "guest-ping"}))
        return 0
    if sys.argv[1] == "exec":
        print(run(" ".join(sys.argv[2:])))
        return 0
    if sys.argv[1] == "shutdown":
        print(call({"execute": "guest-shutdown"}))
        return 0
    print(f"unknown command {sys.argv[1]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
