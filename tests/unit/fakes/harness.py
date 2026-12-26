"""A coding agent CLI for tests, run as a real program: it notes how it was
started in ``$T_NOTES`` and then the lines it reads, turns bracketed paste
on, and exits with the code after ``exit``."""

import json
import os
import sys
import tty

notes = os.environ["T_NOTES"]


def note(**what: object) -> None:
    with open(notes, "a", encoding="utf-8") as f:
        f.write(json.dumps(what) + "\n")


def main() -> None:
    files = {}
    if directory := os.environ.get("T_DIR"):
        files = {n: [oct(os.stat(os.path.join(directory, n)).st_mode & 0o777),
                     open(os.path.join(directory, n), encoding="utf-8").read()] for n in os.listdir(directory)}
    tty.setraw(0)
    os.write(1, (b"" if "T_PLAIN" in os.environ else b"\x1b[?2004h") + b"t-ready\r\n")
    note(argv=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), files=files, pid=os.getpid(),
         dir_mode=oct(os.stat(directory).st_mode & 0o777) if directory else None)
    seen = b""
    while data := os.read(0, 4096):
        note(typed=data.decode("utf-8", "replace"))
        seen = (seen + data)[-20:]
        if b"exit" in seen and seen[-1:].isdigit():
            sys.exit(int(seen[-1:]))


main()
