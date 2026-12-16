#!/usr/bin/env python3
"""Small QEMU guest agent client (diagnostics + graceful shutdown)."""
import base64
import json
import socket
import sys
import time

SOCK = "/tmp/qga.sock"


class Client:
    def __init__(self, path=SOCK):
        self.path = path
        self.buf = b""
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(30)
        self.sock.connect(path)
        self._sync()

    def _sync(self):
        self.sock.sendall(json.dumps({"execute": "guest-sync-delimited", "arguments": {"id": 1}}).encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("guest agent closed the connection")
            self.buf += chunk
        self.buf = b""

    def call(self, payload, timeout=60):
        deadline = time.time() + timeout
        self.sock.sendall(json.dumps(payload).encode() + b"\n")
        while time.time() < deadline:
            if b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                line = line.strip()
                if line:
                    return json.loads(line)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("guest agent closed the connection")
            self.buf += chunk
        raise RuntimeError("timeout talking to the guest agent")

    def run(self, cmd, timeout=60):
        resp = self.call({
            "execute": "guest-exec",
            "arguments": {"path": "/bin/sh", "arg": ["-c", cmd], "capture-output": True},
        })
        pid = (resp.get("return") or {}).get("pid")
        if not pid:
            return f"guest-exec failed: {resp}"
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.call({"execute": "guest-exec-status", "arguments": {"pid": pid}}).get("return") or {}
            if status.get("exitcode") is not None or status.get("signal"):
                out = base64.b64decode(status.get("out-data") or "").decode("utf-8", "replace")
                err = base64.b64decode(status.get("err-data") or "").decode("utf-8", "replace")
                return (out + err).rstrip()
            time.sleep(1)
        return f"guest-exec {pid} timed out"

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    action = sys.argv[1]
    client = Client()
    try:
        if action == "ping":
            print(client.call({"execute": "guest-ping"}))
            return 0
        if action == "exec":
            print(client.run(" ".join(sys.argv[2:])))
            return 0
        if action == "shutdown":
            try:
                client.call({"execute": "guest-shutdown"}, timeout=10)
            except Exception:  # noqa: BLE001 - the agent dies as the guest powers off
                pass
            return 0
    finally:
        client.close()
    print(f"unknown command {action}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
