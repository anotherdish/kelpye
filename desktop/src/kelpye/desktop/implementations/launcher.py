"""``interfaces.launcher.Launcher``: attach, or start a detached core and attach."""

from __future__ import annotations

import asyncio
import logging
import os
import stat
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from kelpye.desktop.interfaces.launcher import START_SECONDS, CoreUnavailable
from kelpye.interfaces.ui.client import Hello, Session, connect
from kelpye.interfaces.ui.visit import SOCKET_ENV, TERMINAL_ENV

log = logging.getLogger("kelpye.desktop.launcher")

ALREADY_SERVING = 3
"""``kelpye-core``'s exit status when another core won the race to the socket."""
MAX_LOG_BYTES = 10 * 1024 * 1024
"""Past this, the log moves to ``core.log.1`` before a core is started."""

_UNSAFE_ENV = frozenset({
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONINSPECT", "PYTHONSAFEPATH",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT",
    SOCKET_ENV, TERMINAL_ENV,  # another core's, when started from one of its terminals
})


def default_log() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".local" / "state"
    return root / "kelpye" / "core.log"


def core_argv(socket: Path) -> list[str]:
    """This interpreter by absolute path, ignoring ``PYTHON*`` variables
    (-E) and keeping the working directory off ``sys.path`` (-P)."""
    return [sys.executable, "-E", "-P", "-m", "kelpye", "serve", "--exit-with-last-client", "--socket", str(socket)]


def core_env(env: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in env.items() if k not in _UNSAFE_ENV and not k.startswith("DYLD_")}


def open_log(path: Path) -> int:
    """Open the log for appending, after checking its directory is this
    user's alone. Refuses a symlink. Rotates a large log first."""
    directory = path.parent
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(directory)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise PermissionError(f"{directory} isn't a directory only this user can use")
    try:
        if os.lstat(path).st_size > MAX_LOG_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise PermissionError(f"{path} isn't this user's file")
    return fd


class SpawnLauncher:
    """Implements ``Launcher``."""

    def __init__(self, socket: Path, log: Path, argv: Sequence[str] | None = None) -> None:
        self._socket = socket
        self._log = log
        self._argv = list(argv) if argv is not None else core_argv(socket)

    @property
    def socket(self) -> Path:
        return self._socket

    @property
    def log(self) -> Path:
        return self._log

    async def _attach(self, hello: Hello) -> Session:
        core = await connect(self._socket)
        return await core.attach(hello)

    async def attach(self, hello: Hello, *, start: bool) -> Session:
        try:
            return await self._attach(hello)
        except (FileNotFoundError, ConnectionRefusedError) as e:
            if not start:
                raise CoreUnavailable(f"no core is serving at {self._socket}") from e
        proc = self._spawn()
        deadline = time.monotonic() + START_SECONDS
        while True:
            try:
                return await self._attach(hello)
            except (FileNotFoundError, ConnectionRefusedError):
                pass
            status = proc.poll()
            if status is not None and status != ALREADY_SERVING:  # another launch won the race: keep trying
                raise CoreUnavailable(f"the core exited with status {status}", self._log)
            if time.monotonic() > deadline:
                raise CoreUnavailable(f"the core didn't start within {START_SECONDS:g} seconds", self._log)
            await asyncio.sleep(0.05)

    def _spawn(self) -> subprocess.Popen[bytes]:
        fd = open_log(self._log)
        try:
            log.info("starting a core: %s", " ".join(self._argv))
            return subprocess.Popen(
                self._argv, cwd="/", env=core_env(dict(os.environ)), stdin=subprocess.DEVNULL, stdout=fd,
                stderr=fd, close_fds=True, start_new_session=True,
            )
        finally:
            os.close(fd)
