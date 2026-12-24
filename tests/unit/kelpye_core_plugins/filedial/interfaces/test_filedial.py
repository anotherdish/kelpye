"""filedial through its keys: the path float and what it asks, the directory
picker, and both Commands run unattended."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.filedial.interfaces import MOVE_PATH
from kelpye_core_plugins.filedial.interfaces.commands import filedial_dir_pick, filedial_file_move
from kelpye_core_plugins.lang.interfaces.edits import TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import FileMoveEdits, Gap, ProviderGaps
from tests import own_init
from tests.unit.interfaces.harness import Driver, async_test, core
from tests.unit.interfaces.harness import edit as type_into
from tests.unit.interfaces.ui.ui_helpers import client, until


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def importing(root: Path, *names: str) -> Handler[Any]:
    """A Provider replacing the first three characters of each of ``names``."""

    async def answer(request: FileMoveEdits) -> WorkspaceEdit:
        return WorkspaceEdit(tuple(
            TextFileEdit(location=local(root / n), version=None, edits=(
                TextEdit(Range(Position(0, 0), Position(0, 3)), request.target.path.stem),)) for n in names))

    return FileMoveEdits.answered_by(answer)


@asynccontextmanager
async def opened(root: Path, *providers: Handler[Any], name: str = "old.txt") -> AsyncIterator[tuple[UserApi, Driver, Buffer]]:
    """``own_init`` with ``root/name`` shown."""
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text("text\n")
    async with core(own_init.activate) as (api, d):
        if providers:
            api.in_scope(local(root)).add_provider("t-server", *providers)
        b = await api.buffers.open(local(root / name))
        client(api).view.show(b)
        yield api, d, b


def path_float(api: UserApi) -> View | None:
    return next((v for v in client(api).layout.floats() if v.buffer.type == MOVE_PATH), None)


async def edit_path(api: UserApi, d: Driver) -> View:
    await d.press("SPC f m")
    await until(lambda: path_float(api) is not None)
    view = path_float(api)
    assert view is not None
    return view


def asking(api: UserApi) -> Callable[[], bool]:
    return lambda: client(api).prompt.active is not None


def screen(d: Driver) -> str:
    """The floats (toasts among them) and the echo area."""
    assert d.frame is not None
    return "\n".join("".join(r.text for r in line.runs) for f in d.frame.floats for line in f.lines) + d.echo()


def says(d: Driver, text: str) -> bool:
    """Whether ``text`` is on the screen, wherever it wraps."""
    return "".join(text.split()) in "".join(screen(d).split())


def at(b: Buffer) -> Path | None:
    return Path(b.location.path) if b.location is not None else None


# --- the path float -------------------------------------------------------------------------


@async_test
async def test_the_float_edits_the_whole_path_and_ret_moves_file_and_buffer(tmp_path: Path) -> None:
    async with opened(tmp_path) as (api, d, b):
        type_into(b, Position(0, 0), "unsaved ")
        view = await edit_path(api, d)
        assert str(view.buffer.text) == str(tmp_path / "old.txt")
        assert view.key_state == NORMAL and client(api).view is view
        assert view.selections.main.head == Position(0, len(str(tmp_path)) + 1)
        await d.press("c w")
        await d.type("new")
        await d.press("RET")
        await until(lambda: at(b) == tmp_path / "new.txt")
        await until(lambda: path_float(api) is None)
        assert not (tmp_path / "old.txt").exists() and (tmp_path / "new.txt").read_text() == "text\n"
        assert b.modified and b.name == "new.txt" and client(api).view.buffer is b
        assert b.undo() and str(b.text) == "text\n"
        type_into(b, Position(0, 0), "x")
        await api.buffers.save(b)
        assert (tmp_path / "new.txt").read_text() == "xtext\n"


@pytest.mark.parametrize("keys", ["ESC", "q", "C-g", "A ESC q", "i C-g", "d C-g C-g"])
@async_test
async def test_cancelling_moves_nothing(tmp_path: Path, keys: str) -> None:
    async with opened(tmp_path) as (api, d, b):
        await edit_path(api, d)
        await d.press(keys)
        await until(lambda: path_float(api) is None)
        assert at(b) == tmp_path / "old.txt" and client(api).view.buffer is b


@async_test
async def test_c_g_first_clears_a_pending_operator(tmp_path: Path) -> None:
    async with opened(tmp_path) as (api, d, _):
        view = await edit_path(api, d)
        await d.press("d C-g")
        assert path_float(api) is view and view.key_state == NORMAL


@pytest.mark.parametrize("keys", [":", "SPC", "o", "v", "/", "@ a", "C-w", "] b", "M-x", "M-SPC", "M--", "TAB", "C-z"])
@async_test
async def test_keys_that_reach_beyond_the_line_do_nothing(tmp_path: Path, keys: str) -> None:
    async with opened(tmp_path) as (api, d, _):
        view = await edit_path(api, d)
        before = str(view.buffer.text)
        await d.press(keys)
        assert path_float(api) is view and client(api).view is view and client(api).prompt.active is None
        assert str(view.buffer.text) == before and view.key_state in (NORMAL, INSERT)


@async_test
async def test_a_path_of_more_than_one_line_is_refused(tmp_path: Path) -> None:
    async with opened(tmp_path) as (api, d, b):
        view = await edit_path(api, d)
        type_into(view.buffer, Position(0, 1), "\n")
        await d.press("RET")
        await until(lambda: says(d, "one line"))
        assert path_float(api) is view and at(b) == tmp_path / "old.txt"


@async_test
async def test_a_failed_move_keeps_the_float_and_its_text(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    async with opened(tmp_path) as (api, d, b):
        view = await edit_path(api, d)
        await d.press("i")
        await d.type("file/")
        await d.press("RET")
        await until(lambda: says(d, "isn't a directory"))
        assert path_float(api) is view and str(view.buffer.text).endswith("/file/old.txt")
        assert at(b) == tmp_path / "old.txt"


@async_test
async def test_a_never_saved_file_just_takes_the_path(tmp_path: Path) -> None:
    async with core(own_init.activate) as (api, d):
        b = await api.buffers.open(local(tmp_path / "old.txt"))
        client(api).view.show(b)
        await edit_path(api, d)
        await d.press("c w")
        await d.type("new")
        await d.press("RET")
        await until(lambda: at(b) == tmp_path / "new.txt")
        assert list(tmp_path.iterdir()) == []


# --- the one question -----------------------------------------------------------------------


@async_test
async def test_overwriting_asks_and_cancel_returns_to_the_text(tmp_path: Path) -> None:
    (tmp_path / "new.txt").write_text("other\n")
    async with opened(tmp_path) as (api, d, b):
        view = await edit_path(api, d)
        await d.press("c w")
        await d.type("new")
        await d.press("RET")
        await until(asking(api))
        await until(lambda: "exists" in d.echo())
        await d.type("cancel")
        await d.press("RET")
        await until(lambda: client(api).view is view)
        assert str(view.buffer.text).endswith("/new.txt") and at(b) == tmp_path / "old.txt"
        await d.press("RET")
        await until(asking(api))
        await d.press("RET")
        await until(lambda: at(b) == tmp_path / "new.txt")
        assert (tmp_path / "new.txt").read_text() == "text\n"


@async_test
async def test_a_file_open_with_unsaved_changes_is_never_overwritten(tmp_path: Path) -> None:
    (tmp_path / "new.txt").write_text("other\n")
    async with opened(tmp_path) as (api, _, b):
        other = await api.buffers.open(local(tmp_path / "new.txt"))
        type_into(other, Position(0, 0), "x")
        with pytest.raises(ValueError, match="unsaved"):
            await api.commands.run(filedial_file_move.with_args(to="new.txt"))
        assert at(b) == tmp_path / "old.txt"


@async_test
async def test_one_prompt_creates_the_directory_and_updates_imports(tmp_path: Path) -> None:
    for n in ("open.txt", "closed.txt"):
        (tmp_path / n).write_text("old\n")
    async with opened(tmp_path, importing(tmp_path, "open.txt", "closed.txt", "old.txt")) as (api, d, b):
        other = await api.buffers.open(local(tmp_path / "open.txt"))
        run = asyncio.create_task(api.commands.run(filedial_file_move.with_args(to="a/b/new.txt")))
        await until(asking(api))
        await until(lambda: "doesn't exist" in d.echo())
        await d.press("RET")
        await asyncio.wait_for(run, 5)
        assert at(b) == tmp_path / "a/b/new.txt" and client(api).prompt.active is None
        assert str(other.text) == "new\n" and other.modified, "an open file is edited, not saved"
        assert (tmp_path / "closed.txt").read_text() == "new\n"
        assert api.buffers.find(local(tmp_path / "closed.txt")) is None
        assert str(b.text) == "newt\n" and b.modified, "the moved file's own imports change at its new place"


@async_test
async def test_move_only_leaves_imports(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n")
    async with opened(tmp_path, importing(tmp_path, "a.txt")) as (api, d, b):
        run = asyncio.create_task(api.commands.run(filedial_file_move.with_args(to="new.txt")))
        await until(asking(api))
        await d.type("only")
        await d.press("RET")
        await asyncio.wait_for(run, 5)
        assert at(b) == tmp_path / "new.txt" and (tmp_path / "a.txt").read_text() == "old\n"


@pytest.mark.parametrize("why", ["starting", "failed", "can't be made"])
@async_test
async def test_imports_that_cant_be_updated_are_said_before_moving(tmp_path: Path, why: str) -> None:
    async def gaps(_: ProviderGaps) -> tuple[Gap, ...]:
        return (Gap("t-server", "is starting", starting=True),)

    async def fail(_: FileMoveEdits) -> None:
        raise RuntimeError("no")

    handler = {"starting": ProviderGaps.answered_by(gaps), "failed": FileMoveEdits.answered_by(fail),
               "can't be made": importing(tmp_path.parent, "elsewhere.txt")}[why]
    async with opened(tmp_path, handler) as (api, d, b):
        run = asyncio.create_task(api.commands.run(filedial_file_move.with_args(to="new.txt")))
        await until(asking(api))
        await until(lambda: says(d, "t-server") and says(d, why))
        await d.press("RET")
        await asyncio.wait_for(run, 5)
        assert at(b) == tmp_path / "new.txt"


@async_test
async def test_a_file_changed_while_asking_stops_the_move(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n")
    async with opened(tmp_path, importing(tmp_path, "a.txt")) as (api, d, b):
        run = asyncio.create_task(api.commands.run(filedial_file_move.with_args(to="sub/new.txt")))
        await until(asking(api))
        (tmp_path / "a.txt").write_text("changed since\n")
        await d.press("RET")
        with pytest.raises(ValueError, match="changed meanwhile"):
            await asyncio.wait_for(run, 5)
        assert at(b) == tmp_path / "old.txt" and not (tmp_path / "sub").exists()


# --- unattended -----------------------------------------------------------------------------


@async_test
async def test_unattended_moves_and_updates_what_it_was_told_to(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("old\n")
    async with opened(tmp_path, importing(tmp_path, "a.txt")) as (api, _, _b):
        with pytest.raises(ValueError, match="create_dirs"):
            await api.commands.run(filedial_file_move.with_args(to="d/new.txt"), unattended=True)
        row = await api.commands.run(filedial_file_move.with_args(to="d/new.txt", create_dirs=True), unattended=True)
        assert row == {"path": str(tmp_path / "d/new.txt"), "imports_updated": [str(tmp_path / "a.txt")],
                       "problem": None}
        (tmp_path / "a.txt").write_text("old\n")
        row = await api.commands.run(filedial_file_move.with_args(to="..", imports=False), unattended=True)
        assert row["path"] == str(tmp_path / "new.txt") and (tmp_path / "a.txt").read_text() == "old\n"


@pytest.mark.security
@async_test
async def test_unattended_never_overwrites_even_a_dangling_link(tmp_path: Path) -> None:
    (tmp_path / "file.txt").write_text("other")
    (tmp_path / "link.txt").symlink_to(tmp_path / "nowhere")
    async with opened(tmp_path) as (api, _, b):
        for to in ("file.txt", "link.txt"):
            with pytest.raises(ValueError, match="only the user"):
                await api.commands.run(filedial_file_move.with_args(to=to), unattended=True)
        with pytest.raises(ValueError, match="pass to"):
            await api.commands.run(filedial_file_move, unattended=True)
        assert at(b) == tmp_path / "old.txt" and (tmp_path / "file.txt").read_text() == "other"


# --- the directory picker -------------------------------------------------------------------


def root_shown(d: Driver, path: Path) -> bool:
    assert d.frame is not None
    return any("".join(r.text for r in line.runs).rstrip(" /").endswith("/".join(path.parts[-2:]))
               for f in d.frame.floats for line in f.lines)


def candidates(api: UserApi) -> list[str]:
    active = client(api).prompt.active
    return [c.label for c in active.candidates] if active is not None else []


@async_test
async def test_the_picker_starts_beside_the_file_and_walks_both_ways(tmp_path: Path) -> None:
    (tmp_path / "top.txt").write_text("")
    async with opened(tmp_path, name="sub/deep/old.txt") as (api, d, _):
        await d.press("M--")
        await until(lambda: candidates(api) == ["old.txt"])
        await until(lambda: root_shown(d, tmp_path / "sub/deep"))
        await d.type("to-p")  # a plain - is text
        await d.press("DEL DEL DEL DEL")
        await d.type("t")
        await d.press("M--")
        await d.press("M--")
        await until(lambda: "top.txt" in candidates(api))
        assert str(client(api).view.buffer.text) == "t", "going up keeps the query"
        await d.press("DEL")
        await d.type("sub/")
        await until(lambda: candidates(api)[:1] == ["sub/"])
        await d.press("RET")
        await until(lambda: candidates(api) == ["deep/", "deep/old.txt"])
        assert str(client(api).view.buffer.text) == "", "entering a directory clears it"
        await d.press("ESC M-- i")  # in normal state too
        await until(lambda: "top.txt" in candidates(api))
        await d.type("top.txt")
        await until(lambda: candidates(api)[:1] == ["top.txt"])
        await d.press("RET")
        await until(lambda: client(api).view.buffer.name == "top.txt")


@async_test
async def test_a_buffer_with_no_file_gets_the_picker_at_the_working_directory(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    async with opened(tmp_path) as (api, d, _):
        client(api).set_workspace(await api.workspaces.open(local(tmp_path)))
        client(api).view.show(api.buffers.create("notes"))
        await d.press("SPC f m")
        await until(lambda: candidates(api) == ["old.txt"])
        assert path_float(api) is None


@async_test
async def test_the_picker_lists_unattended(tmp_path: Path) -> None:
    async with opened(tmp_path, name="sub/old.txt") as (api, _, _b):
        out = await api.commands.run(filedial_dir_pick.with_args(cwd=str(tmp_path)), unattended=True)
        rows = out["results"] if isinstance(out, dict) else out
        assert [r["label"] for r in rows] == ["sub/", "sub/old.txt"]
