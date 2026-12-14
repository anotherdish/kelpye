"""``LocalHost.watch`` (stat polling) and ``FileChangedOnDisk`` for open Buffers."""

from __future__ import annotations

import asyncio
from pathlib import Path, PurePosixPath

import pytest

from kelpye.implementations.core import hosts
from kelpye.implementations.core.hosts import LocalHost
from kelpye.interfaces.hosts.host import ChangeKind, FsChange
from kelpye.interfaces.runtime.events import FileChangedOnDisk
from tests.unit.interfaces.harness import async_test, core, file, logged
from tests.unit.interfaces.ui.ui_helpers import until


@pytest.fixture(autouse=True)
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hosts, "POLL_INTERVAL", 0.01)


@async_test
async def test_watch_a_file_reports_modify_and_delete(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("one")
    host = LocalHost(core=None)  # type: ignore[arg-type]  # watch doesn't use the core
    watch = host.watch(PurePosixPath(f))
    pending = asyncio.ensure_future(anext(watch))  # starts the watch: the baseline is taken now
    await asyncio.sleep(0.05)
    f.write_text("one two")
    assert await pending == FsChange(PurePosixPath(f), ChangeKind.MODIFIED)
    f.unlink()
    assert await anext(watch) == FsChange(PurePosixPath(f), ChangeKind.DELETED)
    await watch.aclose()  # type: ignore[attr-defined]


@async_test
async def test_watch_a_directory_reports_its_children(tmp_path: Path) -> None:
    host = LocalHost(core=None)  # type: ignore[arg-type]
    watch = host.watch(PurePosixPath(tmp_path))
    pending = asyncio.ensure_future(anext(watch))
    await asyncio.sleep(0.05)
    (tmp_path / "new.txt").write_text("x")
    assert await pending == FsChange(PurePosixPath(tmp_path / "new.txt"), ChangeKind.CREATED)
    await watch.aclose()  # type: ignore[attr-defined]


@async_test
async def test_watch_ends_when_the_host_closes(tmp_path: Path) -> None:
    host = LocalHost(core=None)  # type: ignore[arg-type]
    watch = host.watch(PurePosixPath(tmp_path))
    pending = asyncio.ensure_future(anext(watch))
    await asyncio.sleep(0.05)
    await host.close()
    with pytest.raises(StopAsyncIteration):
        await pending


@async_test
async def test_an_outside_change_to_an_open_buffers_file_is_published(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await asyncio.sleep(0.05)
        Path(str(loc.path)).write_text("changed\n")
        await until(lambda: any(r.event.buffer == b.id for r in logged(api, FileChangedOnDisk)))
        [record] = logged(api, FileChangedOnDisk)
        assert record.event.change.kind is ChangeKind.MODIFIED


@async_test
async def test_kelpyes_own_save_is_not_published(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await asyncio.sleep(0.05)
        await api.buffers.save(b)
        await asyncio.sleep(0.1)  # several polls
        assert logged(api, FileChangedOnDisk) == []
