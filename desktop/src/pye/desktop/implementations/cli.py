"""``pye [--socket PATH] [--profile PATH] [FILE ...]``: open a window.

The window attaches to the core serving ``--socket`` (by default
``client.default_socket()``) and starts one if none is, with
``--exit-with-last-client``, so the core goes away with its last window.
Each FILE is visited by the core relative to this directory.

``--profile`` writes this process's spans to PATH, one JSON object per
line (ADR 0012). They join the core's own spans on ``pye.client`` and
``pye.input.seq``.

Exit status: 0 when the window closed, 1 when no core could be reached,
2 for bad arguments.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path
from typing import IO

from pye.interfaces.ui.client import MAX_PATH_BYTES, MAX_VISIT


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pye", description="Open a pye window.")
    parser.add_argument("--socket", type=Path, help="the core's socket (default: the per-user socket)")
    parser.add_argument("--profile", type=Path, help="write this window's spans to this file")
    parser.add_argument("files", nargs="*", help="files to visit")
    args = parser.parse_args(argv)
    if len(args.files) > MAX_VISIT:
        parser.error(f"at most {MAX_VISIT} files")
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


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)

    from opentelemetry.sdk.trace.export import ConsoleSpanExporter, SimpleSpanProcessor
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from pye.desktop.implementations.images import install_limits
    from pye.desktop.implementations.window import OWNER, MainWindow, working_directory
    from pye.desktop.interfaces.launcher import new_launcher
    from pye.implementations.core.implementations.trace.otel import OtelTracer

    app = QApplication(sys.argv[:1])  # Qt's own options come from the environment, not the file list
    app.setApplicationName("pye")
    app.setDesktopFileName("pye")
    app.setQuitOnLastWindowClosed(False)  # the window's ``closed`` decides, shown or not
    install_limits()

    tracer = OtelTracer(running_owner=lambda: OWNER)
    profile = None
    if args.profile is not None:
        try:
            profile = _profile_file(args.profile)
        except OSError as e:
            print(f"pye: can't write {args.profile}: {e.strerror}", file=sys.stderr)
            return 2
        exporter = ConsoleSpanExporter(out=profile, formatter=lambda span: span.to_json(indent=None) + "\n")
        tracer.add_processor(SimpleSpanProcessor(exporter))
        tracer.start()

    window = MainWindow(new_launcher(args.socket), visit=args.files, cwd=working_directory(), tracer=tracer)
    status = 0

    def fatal(message: str) -> None:
        nonlocal status
        status = 1
        print(f"pye: {message}", file=sys.stderr)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QMessageBox.critical(None, "pye", message)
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
    return status or code


if __name__ == "__main__":
    sys.exit(main())
