"""Reaching or starting a core (desktop interfaces/launcher.py). Qt-free."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from kelpye.desktop.implementations.launcher import open_log
from kelpye.desktop.interfaces.launcher import CoreUnavailable, new_launcher
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, CloseRequested, Exit, Frame, Hello

HELLO = Hello(PROTOCOL_VERSION, "test", 80, 24, 8.0, 16.0)


@pytest.fixture
def socket(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # a started core writes a starter init.py
    directory = tempfile.mkdtemp(prefix="kelpye-", dir="/tmp")  # short, for sun_path
    try:
        yield Path(directory) / "core.sock"
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def recorder(out: Path) -> list[str]:
    """A command that writes its environment and working directory to ``out`` and fails."""
    script = f"import json, os; open({str(out)!r}, 'w').write(json.dumps([dict(os.environ), os.getcwd()])); raise SystemExit(1)"
    return [sys.executable, "-c", script]


@pytest.mark.security
def test_an_insecure_socket_directory_raises_and_starts_nothing(socket: Path, tmp_path: Path) -> None:
    socket.parent.chmod(0o755)
    marker = tmp_path / "ran"
    launcher = new_launcher(socket, argv=recorder(marker))
    with pytest.raises(PermissionError):
        asyncio.run(launcher.attach(HELLO, start=True))
    assert not marker.exists()


def test_without_start_nothing_listening_is_unavailable(socket: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    with pytest.raises(CoreUnavailable) as e:
        asyncio.run(new_launcher(socket, argv=recorder(marker)).attach(HELLO, start=False))
    assert e.value.log is None and not marker.exists()


@pytest.mark.security
def test_a_started_core_gets_a_clean_environment_and_runs_from_root(
    socket: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTHONPATH", "/hostile")
    monkeypatch.setenv("LD_PRELOAD", "hostile.so")
    monkeypatch.setenv("KELPYE_TEST_KEPT", "yes")
    monkeypatch.setenv("KELPYE_SOCKET", "/another/core.sock")  # another core's terminal
    monkeypatch.setenv("KELPYE_TERMINAL", "b7")
    out = tmp_path / "env.json"
    launcher = new_launcher(socket, argv=recorder(out))
    with pytest.raises(CoreUnavailable) as e:  # the recorder exits without serving
        asyncio.run(launcher.attach(HELLO, start=True))
    assert e.value.log == launcher.log and "status 1" in str(e.value)
    env, cwd = json.loads(out.read_text())
    assert cwd == "/"
    assert "PYTHONPATH" not in env and "LD_PRELOAD" not in env and env["KELPYE_TEST_KEPT"] == "yes"
    assert "KELPYE_SOCKET" not in env and "KELPYE_TERMINAL" not in env
    assert launcher.log.stat().st_mode & 0o777 == 0o600
    assert launcher.log.parent.stat().st_mode & 0o777 == 0o700


@pytest.mark.security
def test_the_log_refuses_a_symlink(tmp_path: Path) -> None:
    (tmp_path / "kelpye").mkdir(mode=0o700)
    (tmp_path / "kelpye" / "core.log").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(OSError):
        open_log(tmp_path / "kelpye" / "core.log")
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.security
def test_the_log_refuses_a_shared_directory(tmp_path: Path) -> None:
    (tmp_path / "kelpye").mkdir(mode=0o755)
    (tmp_path / "kelpye").chmod(0o755)
    with pytest.raises(PermissionError):
        open_log(tmp_path / "kelpye" / "core.log")


def test_starts_a_real_core_that_exits_with_its_last_window(socket: Path) -> None:
    async def body() -> None:
        launcher = new_launcher(socket)
        session = await launcher.attach(HELLO, start=True)
        outputs = []
        async for out in session.output():
            outputs.append(out)
            if isinstance(out, Frame) and len(outputs) == 1:
                await session.send(CloseRequested())
        assert isinstance(outputs[0], Frame) and outputs[-1] == Exit("kelpye exited")
        await session.close()

    asyncio.run(body())
    deadline = time.monotonic() + 10
    while socket.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not socket.exists()
    assert os.stat(socket.parent).st_mode & 0o777 == 0o700
