"""Reaching a core, starting one if needed. Qt-free, asyncio.

The Launcher attaches to the core serving at the socket. When nothing is
listening there and the caller allows it, it starts ``kelpye-core serve
--exit-with-last-client`` as a detached process and attaches once it is
up. It never starts a core when the socket or its directories fail the
checks of ``client.connect``: someone else may be in the way, and starting
another core wouldn't help.

The started core gets a cleaned environment (no ``PYTHON*`` or dynamic
loader variables, which a project's environment could set and a
long-lived core would otherwise keep for every later window, and no
``KELPYE_SOCKET`` or ``KELPYE_TERMINAL`` of another core), runs from
``/``, and writes its log to ``log``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from kelpye.interfaces.ui.client import Hello, Session

START_SECONDS = 10.0
"""How long ``attach(start=True)`` waits for a core it started."""


class CoreUnavailable(Exception):
    """No core answered, and none could be started. ``log`` is where a
    started core wrote why, if one was started."""

    def __init__(self, message: str, log: Path | None = None) -> None:
        super().__init__(message)
        self.log = log


class Launcher(Protocol):
    @property
    def socket(self) -> Path: ...

    @property
    def log(self) -> Path:
        """``$XDG_STATE_HOME/kelpye/core.log``, by default ``~/.local/state/kelpye/core.log``."""
        ...

    async def attach(self, hello: Hello, *, start: bool) -> Session:
        """Attach to the core at ``socket``. If nothing is listening there
        and ``start`` is true, start a core, wait up to ``START_SECONDS``
        for it, and attach to it.

        Raises PermissionError if the socket or its directories fail the
        checks of ``client.connect`` (and then starts nothing),
        ProtocolMismatch if the core refuses ``hello``, and CoreUnavailable
        when no core could be reached or started.
        """
        ...


def new_launcher(socket: Path | None = None, *, argv: Sequence[str] | None = None) -> Launcher:
    """``socket`` defaults to ``client.default_socket()``. ``argv`` replaces
    the command that starts a core (for tests)."""
    from kelpye.desktop.implementations.launcher import SpawnLauncher, default_log
    from kelpye.interfaces.ui.client import default_socket

    return SpawnLauncher(socket or default_socket(), default_log(), argv)
