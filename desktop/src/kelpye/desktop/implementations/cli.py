"""``kelpye [--socket PATH] [--profile PATH] [--wait] [--new-window] [FILE ...]``.

With FILEs, and a core with a window already serving ``--socket``, else
``$KELPYE_SOCKET``, else ``client.default_socket()``, the FILEs open in that
window (a Visit, ``ui/visit.py``) and no window opens: beside the terminal
named by ``$KELPYE_TERMINAL`` when the socket is ``$KELPYE_SOCKET``, else
in the most recently active window. This is checked before Qt loads.

Otherwise a window opens. It attaches to the core serving the socket and
starts one if none is, with ``--exit-with-last-client``, so the core goes
away with its last window. Each FILE is visited by the core relative to
this directory. ``--new-window`` always opens a window.

``--wait`` returns once every FILE is finished (``visit-done``, or closing
it) or aborted (``visit-cancel``), for ``EDITOR``; a window it opened then
closes. Ctrl-C stops waiting and leaves the FILEs open.

``--profile`` writes this process's spans to PATH, one JSON object per
line. They join the core's own spans on ``kelpye.client`` and
``kelpye.input.seq``.

Exit status: 0 when the window closed or the FILEs were opened (with
``--wait``: finished); 1 when no core could be reached, or with ``--wait``
when a FILE was aborted or the window or core went away; 2 for bad
arguments; 130 for Ctrl-C while waiting.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import IO

from kelpye.interfaces.ui.client import MAX_PATH_BYTES, MAX_VISIT, PROTOCOL_VERSION, connect, default_socket
from kelpye.interfaces.ui.visit import SOCKET_ENV, TERMINAL_ENV, Visit

log = logging.getLogger("kelpye.desktop.cli")


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kelpye", description="Open a kelpye window.")
    parser.add_argument("--socket", type=Path, help="the core's socket (default: the per-user socket)")
    parser.add_argument("--profile", type=Path, help="write this window's spans to this file")
    parser.add_argument("--wait", action="store_true", help="return once the files are finished (for EDITOR)")
    parser.add_argument("--new-window", action="store_true", help="open a new window even if one is open")
    parser.add_argument("files", nargs="*", help="files to visit")
    args = parser.parse_args(argv)
    if len(args.files) > MAX_VISIT:
        parser.error(f"at most {MAX_VISIT} files")
    if args.wait and not args.files:
        parser.error("--wait needs files")
    for f in args.files:
        try:
            size = len(f.encode("utf-8"))
        except UnicodeEncodeError:
            parser.error(f"can't visit {f.encode('utf-8', 'backslashreplace').decode()!r}: the name isn't UTF-8")
        if not f or "\0" in f or size > MAX_PATH_BYTES:
            parser.error(f"can't visit {f!r}")
    return args


def _profile_file(path: Path) -> IO[str]:
    """A new or truncated file only this user can read; never through a symbolic link."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def working_directory() -> str:
    try:
        return os.getcwd()
    except OSError:
        return ""


def target(socket: Path | None, env: Mapping[str, str]) -> tuple[Path, str | None]:
    """The socket to visit through, and the terminal hint to send: only
    when that socket is ``$KELPYE_SOCKET``, whose terminal the hint names."""
    ours = env.get(SOCKET_ENV) or None
    chosen = socket if socket is not None else Path(ours) if ours is not None else default_socket()
    terminal = env.get(TERMINAL_ENV) or None
    return chosen, terminal if ours is not None and Path(ours) == chosen else None


async def forward(socket: Path, terminal: str | None, files: list[str], cwd: str, *, wait: bool) -> int | None:
    """Visit ``files`` in a window of the core at ``socket``. Returns the
    exit status, or None when no window took them (no core, none attached,
    or a refusal), for the caller to open one.
    """
    try:
        request = Visit(PROTOCOL_VERSION, cwd, tuple(files), terminal, wait)
        core = await connect(socket)
    except (OSError, ValueError):
        return None
    try:
        try:
            visiting = await core.visit(request)
        except Exception as e:  # noqa: BLE001 - no core, or a refusal: a window shows why
            log.debug("the Visit didn't go through: %s", e)
            return None
        if visiting.client is None:
            return None
        if not wait:
            return 0
        print("kelpye: waiting for you to finish (visit-done) or abort (visit-cancel)", file=sys.stderr)
        try:
            return 0 if await visiting.wait() else 1
        finally:
            await visiting.close()
    finally:
        await core.close()


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    socket = args.socket
    if args.files and not args.new_window:
        socket, terminal = target(args.socket, os.environ)
        try:
            status = asyncio.run(forward(socket, terminal, args.files, working_directory(), wait=args.wait))
        except KeyboardInterrupt:
            return 130
        if status is not None:
            return status

    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from kelpye.desktop.implementations.images import install_limits
    from kelpye.desktop.implementations.window import OWNER, MainWindow
    from kelpye.desktop.interfaces.launcher import new_launcher
    from kelpye.implementations.core.implementations.trace.otel import OtelTracer

    app = QApplication(sys.argv[:1])  # Qt's own options come from the environment, not the file list
    app.setApplicationName("kelpye")
    app.setDesktopFileName("kelpye")
    app.setQuitOnLastWindowClosed(False)  # the window's ``closed`` decides, shown or not
    install_limits()

    tracer = OtelTracer(running_owner=lambda: OWNER)
    profile = None
    if args.profile is not None:
        try:
            profile = _profile_file(args.profile)
        except OSError as e:
            print(f"kelpye: can't write {args.profile}: {e.strerror}", file=sys.stderr)
            return 2
        exporter = ConsoleSpanExporter(out=profile, formatter=lambda span: span.to_json(indent=None) + "\n")
        tracer.add_processor(SimpleSpanProcessor(exporter))
        tracer.start()

    window = MainWindow(new_launcher(socket), visit=args.files, cwd=working_directory(), wait=args.wait,
                        tracer=tracer)
    status = 0

    def fatal(message: str) -> None:
        nonlocal status
        status = 1
        print(f"kelpye: {message}", file=sys.stderr)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QMessageBox.critical(None, "kelpye", message)
        app.exit(1)

    window.fatal.connect(fatal)
    window.closed.connect(app.quit)
    # Ctrl-C and SIGTERM close the window the same way the window manager does.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: window.close())
    ticker = QTimer()
    ticker.timeout.connect(lambda: None)  # lets Python run its signal handlers while Qt waits
    ticker.start(200)

    window.start()
    try:
        code = app.exec()
    finally:
        window.wire.stop()
        if profile is not None:
            tracer.stop()
            profile.close()
    if args.wait and not window.visit_ok:
        return status or 1
    return status or code


if __name__ == "__main__":
    sys.exit(main())
