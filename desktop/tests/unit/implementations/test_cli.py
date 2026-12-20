"""``kelpye FILE`` forwarding to a window that is already open (cli.py, ui/visit.py), before Qt loads."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.desktop.implementations.cli import _arguments, forward, target
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Hello, Session, serve, start_core

HELLO = Hello(PROTOCOL_VERSION, "test", 80, 24, 8.0, 16.0)


def test_the_terminal_hint_goes_only_to_the_core_whose_terminal_it_names(tmp_path: Path) -> None:
    ours, other = tmp_path / "ours.sock", tmp_path / "other.sock"
    env = {"KELPYE_SOCKET": str(ours), "KELPYE_TERMINAL": "b3"}
    assert target(None, env) == (ours, "b3")
    assert target(ours, env) == (ours, "b3")
    assert target(other, env) == (other, None)
    assert target(None, {"KELPYE_TERMINAL": "b3"})[1] is None  # no socket of its own: not ours
    assert target(other, {}) == (other, None)


def test_wait_needs_files() -> None:
    with pytest.raises(SystemExit) as e:
        _arguments(["--wait"])
    assert e.value.code == 2
    assert _arguments(["--wait", "--new-window", "a"]).new_window


@asynccontextmanager
async def served(*, attach: bool) -> AsyncIterator[tuple[Path, Session | None, object]]:
    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = await start_core(config_dir=None, init=lambda api: None)
    try:
        server = await serve(core, directory / "core.sock")
        session = await core.attach(HELLO) if attach else None
        try:
            yield server.socket, session, core
        finally:
            if session is not None:
                await session.close()
            await server.close()
    finally:
        await core.close()
        shutil.rmtree(directory, ignore_errors=True)


def test_forwards_to_an_open_window_and_waits(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")

    async def go() -> None:
        async with served(attach=True) as (socket, _, core):
            assert await forward(socket, None, ["a.txt"], str(tmp_path), wait=False) == 0
            waiting = asyncio.create_task(forward(socket, None, ["a.txt"], str(tmp_path), wait=True))
            buffers = core.buffers  # type: ignore[attr-defined]
            for _ in range(250):
                b = next((b for b in buffers.all() if b.name == "a.txt"), None)
                if b is not None and core.visits.waiting(b):  # type: ignore[attr-defined]
                    break
                await asyncio.sleep(0.02)
            core.visits.finish(b, False)  # type: ignore[attr-defined]  # as visit-cancel does
            assert await asyncio.wait_for(waiting, 5) == 1

    asyncio.run(asyncio.wait_for(go(), 15))


def test_no_window_or_no_core_leaves_it_to_a_new_window(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")

    async def go() -> None:
        async with served(attach=False) as (socket, _, _):
            assert await forward(socket, None, ["a.txt"], str(tmp_path), wait=True) is None
        assert await forward(tmp_path / "gone.sock", None, ["a.txt"], str(tmp_path), wait=False) is None
        assert await forward(tmp_path / "gone.sock", None, ["a.txt"], "", wait=False) is None  # no cwd

    asyncio.run(asyncio.wait_for(go(), 15))
