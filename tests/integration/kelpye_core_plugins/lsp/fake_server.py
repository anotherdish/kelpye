"""A minimal language server on stdio, run as a real process by
test_real_process.py. With ``FAKE_LS_STUBBORN=1`` it never answers
``shutdown`` and ignores ``exit``, so only a kill ends it. It starts a
grandchild that sleeps, writing its pid to ``FAKE_LS_CHILD_PID`` if set, so
tests can see the whole process group go.
"""

import json
import os
import subprocess
import sys

STUBBORN = os.environ.get("FAKE_LS_STUBBORN") == "1"


def read() -> dict | None:
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line == b"\r\n":
            break
        name, _, value = line.decode("ascii").partition(":")
        if name.lower() == "content-length":
            length = int(value)
    assert length is not None
    return json.loads(sys.stdin.buffer.read(length))


def send(message: dict) -> None:
    body = json.dumps(message).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def main() -> int:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    if path := os.environ.get("FAKE_LS_CHILD_PID"):
        with open(path, "w") as f:
            f.write(str(child.pid))
    sys.stderr.write("fake-server started\n")
    sys.stderr.flush()
    while (message := read()) is not None:
        method, id = message.get("method"), message.get("id")
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": id, "result": {
                "capabilities": {"textDocumentSync": 2, "hoverProvider": True, "positionEncoding": "utf-32"}}})
        elif method == "textDocument/hover":
            send({"jsonrpc": "2.0", "id": id, "result": {"contents": "real hover"}})
        elif method == "shutdown":
            if not STUBBORN:
                send({"jsonrpc": "2.0", "id": id, "result": None})
        elif method == "exit":
            if not STUBBORN:
                child.kill()
                return 0
        elif id is not None:
            send({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": method}})
    return 1


if __name__ == "__main__":
    sys.exit(main())
