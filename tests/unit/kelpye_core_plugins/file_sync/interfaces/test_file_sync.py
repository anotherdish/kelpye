"""The bundled ``file-sync`` Plugin (``plugins/file_sync.py``): a file
changed outside kelpye reloads, merges, or opens a review, by
``file-sync.prompt``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from kelpye.interfaces.hosts.host import WriteConflict
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import FileSyncPlugin
from kelpye_core_plugins.file_sync.interfaces import DiskReviews
from tests.unit.interfaces.harness import async_test, core, edit, file
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    from kelpye.implementations.core import hosts
    from kelpye_core_plugins.file_sync.implementations import controller

    monkeypatch.setattr(hosts, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(controller, "DEBOUNCE", 0.01)


def enable(**config: str) -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        api.enable(FileSyncPlugin, **config)

    return init


def write(loc: Location, text: str) -> None:
    Path(loc.path).write_text(text, encoding="utf-8")


async def shown(api: PluginApi, loc: Location) -> Buffer:
    b = await api.buffers.open(loc)
    client(api).view.show(b)
    return b


def review_view(api: PluginApi) -> View | None:
    return next((f for f in client(api).layout.floats() if f.buffer.name.startswith("*disk changes:")), None)


async def reviewing(api: PluginApi) -> View:
    await until(lambda: review_view(api) is not None)
    v = review_view(api)
    assert v is not None
    return v


A = "one\ntwo\nthree\nfour\nfive\n"


@async_test
async def test_an_unmodified_buffer_reloads(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        write(loc, "one\nTWO\nthree\nfour\nfive\n")
        await until(lambda: str(b.text) == "one\nTWO\nthree\nfour\nfive\n")
        assert not b.modified and b.disk_changed is None
        assert review_view(api) is None


@async_test
async def test_changes_apart_from_unsaved_edits_merge_and_undo_takes_them_back(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(0, 0), "my ")
        write(loc, "one\ntwo\nthree\nfour\nFIVE\n")
        await until(lambda: str(b.text) == "my one\ntwo\nthree\nfour\nFIVE\n")
        assert review_view(api) is None and b.modified and b.disk_changed is None
        assert b.undo()
        assert str(b.text) == "my one\ntwo\nthree\nfour\nfive\n"


@async_test
async def test_an_overlapping_change_opens_a_review_and_accept_takes_the_file(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nFIVE\n")
        v = await reviewing(api)
        diff = str(v.buffer.text)
        assert "-my two" in diff and "+their two" in diff and "conflict" in diff
        assert client(api).view.id == v.id  # focused
        await api.commands.run("file-sync-hunk-accept")
        assert str(b.text) == "one\ntheir two\nthree\nfour\nFIVE\n"
        assert not b.modified and review_view(api) is None
        assert b.undo()
        assert str(b.text) == "one\nmy two\nthree\nfour\nfive\n"


@async_test
async def test_reject_keeps_the_buffer_and_the_next_save_overwrites(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nfive\n")
        await reviewing(api)
        await api.commands.run("file-sync-hunk-reject")
        assert str(b.text) == "one\nmy two\nthree\nfour\nfive\n" and b.modified
        await api.buffers.save(b)
        assert Path(loc.path).read_text(encoding="utf-8") == str(b.text)


@async_test
async def test_hunks_can_be_decided_by_number(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable(prompt="always")) as (api, _):
        b = await shown(api, loc)
        write(loc, "ONE\ntwo\nthree\nfour\nFIVE\n")
        await reviewing(api)
        await api.commands.run("file-sync-hunk-reject", hunk=2)
        assert review_view(api) is not None  # hunk 1 still undecided
        await api.commands.run("file-sync-hunk-accept", hunk=1)
        assert str(b.text) == "ONE\ntwo\nthree\nfour\nfive\n"


@async_test
async def test_never_lets_the_file_win(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable(prompt="never")) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nfive\n")
        await until(lambda: str(b.text) == "one\ntheir two\nthree\nfour\nfive\n")
        assert b.undo()
        assert str(b.text) == "one\nmy two\nthree\nfour\nfive\n"


@async_test
async def test_a_deleted_file_keeps_the_buffer_and_saving_recreates_it(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        Path(loc.path).unlink()
        await until(lambda: b.disk_stat is None)
        assert str(b.text) == A and b.modified
        await api.buffers.save(b)
        assert Path(loc.path).read_text(encoding="utf-8") == A


@async_test
async def test_defer_keeps_the_mark_and_a_refused_save_reopens_the_review(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nfive\n")
        await reviewing(api)
        await api.commands.run("file-sync-review-defer")
        assert review_view(api) is None and b.disk_changed is not None

        @command("test-save")
        async def save() -> None:
            await api.buffers.save(b)

        api.register_command(save)
        with pytest.raises(WriteConflict):
            await api.commands.run("test-save")
        await reviewing(api)


@async_test
async def test_a_review_waits_for_its_buffer_to_be_focused(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await api.buffers.open(loc)  # not shown
        first = client(api).view
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nfive\n")
        await until(lambda: b.disk_changed is not None)
        await asyncio.sleep(0.1)
        assert review_view(api) is None
        first.show(b)
        client(api).layout.open(api.buffers.create("other"))  # takes focus
        client(api).layout.focus(first)
        await reviewing(api)


@async_test
async def test_the_review_follows_a_file_changed_again(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(1, 0), "my ")
        write(loc, "one\ntheir two\nthree\nfour\nfive\n")
        v = await reviewing(api)
        write(loc, "one\ntheir second two\nthree\nfour\nfive\n")
        await until(lambda: "+their second two" in str(v.buffer.text) if review_view(api) else False)
        await api.commands.run("file-sync-hunk-accept")
        assert str(b.text) == "one\ntheir second two\nthree\nfour\nfive\n"


def test_settings_are_read_per_buffer() -> None:
    from kelpye_core_plugins.file_sync.interfaces import MAX_DIFF_BYTES, PROMPT

    assert PROMPT.read_at == MAX_DIFF_BYTES.read_at == "buffer"


# --- reviews for other Plugins ---------------------------------------------------------------


@async_test
async def test_a_given_change_is_decided_hunk_by_hunk_and_left_unsaved(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        edit(b, Position(0, 0), "my ")
        await api.service(DiskReviews).review(b, A, "ONE\ntwo\nthree\nfour\nFIVE\n", title="goes back")
        v = await reviewing(api)
        assert "a.txt goes back: 2 changes, 1 conflict" in v.buffer.text.line(0)
        await api.buffers.save(b)  # settles nothing: it isn't the file's change
        await asyncio.sleep(0.05)
        await api.commands.run("file-sync-hunk-reject", view=await reviewing(api), hunk=1)
        await api.commands.run("file-sync-hunk-accept", view=await reviewing(api), hunk=2)
        assert str(b.text) == "my one\ntwo\nthree\nfour\nFIVE\n" and b.modified
        assert Path(loc.path).read_text() == "my " + A
        await api.buffers.save(b)
        assert Path(loc.path).read_text().endswith("FIVE\n")


@async_test
async def test_a_given_change_and_the_files_own_are_both_taken(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", A)
    async with core(enable()) as (api, _):
        b = await shown(api, loc)
        await api.service(DiskReviews).review(b, A, A.replace("one", "ONE"), title="goes back")
        await reviewing(api)
        await asyncio.sleep(0.1)  # the watch has its first look at the file only after the Buffer opens
        write(loc, A.replace("five", "FIVE"))
        await until(lambda: b.disk_changed is not None)
        await asyncio.sleep(0.05)
        assert "goes back" in (await reviewing(api)).buffer.text.line(0)
        await api.commands.run("file-sync-hunks-accept", view=await reviewing(api))
        await until(lambda: str(b.text) == A.replace("one", "ONE").replace("five", "FIVE"))
