"""``kelpye-core serve`` as a process (src/kelpye/__main__.py, ADR 0014)."""

from __future__ import annotations

import asyncio
import logging
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from kelpye.__main__ import ALREADY_SERVING, SafeFormatter
from kelpye.interfaces.ui.client import CloseRequested, Exit, connect
from tests.unit.interfaces.harness import HELLO, Driver, async_test


@pytest.fixture
def socket() -> Iterator[Path]:
    directory = tempfile.mkdtemp(prefix="kelpye-", dir="/tmp")  # short, for sun_path
    try:
        yield Path(directory) / "core.sock"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def start(socket: Path, *extra: str) -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "kelpye", "serve", "--no-init", "--socket", str(socket), *extra],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    deadline = time.monotonic() + 10
    while not socket.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            proc.kill()
            out = proc.communicate()[0].decode(errors="replace")
            raise AssertionError(f"the core didn't start: {out}")
        time.sleep(0.02)
    return proc


def stopped(proc: subprocess.Popen[bytes]) -> int:
    try:
        return proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()


def test_serves_until_sigterm_then_removes_its_socket(socket: Path) -> None:
    proc = start(socket)

    async def attach() -> None:
        remote = await connect(socket)
        d = Driver(await remote.attach(HELLO))
        while d.frame is None:
            await asyncio.sleep(0.01)
        await remote.close()

    asyncio.run(attach())
    proc.send_signal(signal.SIGTERM)
    assert stopped(proc) == 0
    assert not socket.exists()


def test_a_second_core_on_the_same_socket_exits_with_status_3(socket: Path) -> None:
    first = start(socket)
    try:
        second = subprocess.run(
            [sys.executable, "-m", "kelpye", "serve", "--no-init", "--socket", str(socket)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
        )
        assert second.returncode == ALREADY_SERVING
    finally:
        first.send_signal(signal.SIGTERM)
        stopped(first)


def test_with_exit_with_last_client_it_exits_when_nobody_attaches(socket: Path) -> None:
    proc = start(socket, "--exit-with-last-client", "--start-grace", "0.3")
    assert stopped(proc) == 0
    assert not socket.exists()


@async_test
async def test_with_exit_with_last_client_closing_the_last_window_exits(socket: Path) -> None:
    proc = start(socket, "--exit-with-last-client")
    remote = await connect(socket)
    d = Driver(await remote.attach(HELLO))
    await d.session.send(CloseRequested())
    async with d._changed:
        await d._changed.wait_for(lambda: any(isinstance(o, Exit) for o in d.outputs))
    assert Exit("kelpye exited") in d.outputs
    await remote.close()
    assert await asyncio.to_thread(stopped, proc) == 0


@pytest.mark.security
def test_log_lines_show_escapes_visibly() -> None:
    record = logging.LogRecord("kelpye", logging.WARNING, __file__, 1, "opened %s", ("\x1b[2Jevil‮",), None)
    out = SafeFormatter("%(message)s").format(record)
    assert out == "opened ^[[2Jevil<U+202E>"
