"""The ``WorkspaceEdits`` Service (lang/interfaces/edits.py): checks first,
one confirmation from the user for deletes and overwrites, then the
operations in order.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.core_settings import HOSTS
from kelpye.interfaces.hosts.host import ByteStream, ChangeKind, FsChange, Host
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.events import BufferChanged, BufferSaved, EventId, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, ActivePrompt
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lang.interfaces.edits import (
    CreateFile,
    DeleteFile,
    EditOutcome,
    EditReport,
    FileOperation,
    IfExists,
    RenameFile,
    TextFileEdit,
    WorkspaceEdit,
    WorkspaceEdits,
)
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.harness import async_test, core, edit, editing, logged, view
from tests.unit.interfaces.ui.ui_helpers import client, until

START = Position(0, 0)
TITLE = "t-rename"


def setup(api: UserApi) -> None:
    editing(api)
    api.enable(LangPlugin)


def at(path: Path) -> Location:
    return Location.parse(path.as_uri())


def files(tmp_path: Path, tree: Mapping[str, str]) -> Location:
    """Write ``tree`` under ``tmp_path/ws``; returns that root."""
    root = tmp_path / "ws"
    root.mkdir()
    for name, text in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return at(root)


def insert(location: Location, text: str, version: int | None = None) -> TextFileEdit:
    return TextFileEdit(location=location, version=version, edits=(TextEdit(Range(START, START), text),))


def under(root: Location, name: str) -> Location:
    return Location(root.host, root.path / name)


def disk(location: Location) -> str | None:
    path = Path(str(location.path))
    return path.read_text() if path.exists() else None


async def apply(api: PluginApi, *ops: FileOperation, root: Location, confirm_in: View | None = None) -> EditReport:
    """Apply where nothing should be asked: a prompt would time this out."""
    service = api.service(WorkspaceEdits)
    return await asyncio.wait_for(
        service.apply(WorkspaceEdit(ops), root=root, title=TITLE, confirm_in=confirm_in), 2)


async def asking(api: PluginApi, *ops: FileOperation, root: Location) -> tuple[asyncio.Task[EditReport], ActivePrompt]:
    """Start applying with a confirmation in the active View; wait for its prompt."""
    service = api.service(WorkspaceEdits)
    task = asyncio.ensure_future(
        service.apply(WorkspaceEdit(ops), root=root, title=TITLE, confirm_in=view(api)))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if task.done():
        task.result()  # raises what apply raised
        pytest.fail("finished without asking")
    active = client(api).prompt.active
    assert active is not None
    return task, active


async def finish(task: asyncio.Task[EditReport]) -> EditReport:
    """A second prompt would leave the task waiting, so this times out."""
    return await asyncio.wait_for(task, 2)


async def opened(api: PluginApi, location: Location, *, modified: bool = False) -> Buffer:
    b = await api.buffers.open(location)
    if modified:
        edit(b, START, "unsaved ")
    return b


def refused(report: EditReport, failed: FileOperation | None = None) -> None:
    assert report.outcome is EditOutcome.REFUSED and report.done == () and report.reason
    if failed is not None:
        assert report.failed == failed


# --- checks: refused before anything changes ---------------------------------------------


@pytest.mark.security
@async_test
async def test_outside_root_refused(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    (tmp_path / "ws-evil").mkdir()
    (tmp_path / "ws-evil" / "b.txt").write_text("b")
    a, b = under(root, "a.txt"), at(tmp_path / "ws-evil" / "b.txt")  # a sibling sharing the root's prefix
    async with core(setup) as (api, _):
        for op in (insert(b, "x"), CreateFile(location=at(tmp_path / "new.txt")),
                   RenameFile(source=a, target=at(tmp_path / "a.txt")), DeleteFile(location=b)):
            report = await apply(api, insert(a, "x"), op, root=root, confirm_in=view(api))
            refused(report, op)
            assert client(api).prompt.active is None
        assert (disk(a), disk(b)) == ("a", "b")
        assert not (tmp_path / "new.txt").exists() and not (tmp_path / "a.txt").exists()
        assert api.buffers.find(a) is None  # not even opened


@pytest.mark.security
@async_test
async def test_symlink_escape_refused(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    ws, outside = Path(str(root.path)), tmp_path / "outside"
    outside.mkdir()
    (outside / "keys").write_text("k")
    (ws / "link").symlink_to(outside, target_is_directory=True)
    (ws / "to-file").symlink_to(outside / "keys")
    (ws / "dangling").symlink_to(outside / "planted")
    a = under(root, "a.txt")
    async with core(setup) as (api, _):
        for op in (insert(under(root, "link/keys"), "x"), insert(under(root, "to-file"), "x"),
                   CreateFile(location=under(root, "link/new.txt")), CreateFile(location=under(root, "dangling")),
                   RenameFile(source=a, target=under(root, "link/a.txt")),
                   RenameFile(source=under(root, "link/keys"), target=under(root, "keys")),
                   DeleteFile(location=under(root, "link/keys"))):
            refused(await apply(api, insert(a, "x"), op, root=root, confirm_in=view(api)), op)
            assert client(api).prompt.active is None
        assert disk(a) == "a" and sorted(p.name for p in outside.iterdir()) == ["keys"]
        assert (outside / "keys").read_text() == "k" and not (ws / "keys").exists()


@pytest.mark.security
@async_test
async def test_symlink_inside_root_allowed(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "real/b.txt": "b"})
    ws = Path(str(root.path))
    (ws / "alias").symlink_to(ws / "real", target_is_directory=True)
    (tmp_path / "ws-link").symlink_to(ws, target_is_directory=True)
    async with core(setup) as (api, d):
        assert d is not None
        report = await apply(api, insert(under(root, "alias/b.txt"), "x"),
                             CreateFile(location=under(root, "alias/new.txt")),
                             RenameFile(source=under(root, "a.txt"), target=under(root, "alias/a.txt")), root=root)
        assert report.outcome is EditOutcome.APPLIED
        assert (ws / "real" / "b.txt").read_text() == "xb" and (ws / "real" / "new.txt").exists()
        assert (ws / "real" / "a.txt").read_text() == "a"
        task, _ = await asking(api, DeleteFile(location=under(root, "alias")), root=root)  # the link itself
        await d.press("RET")
        assert (await finish(task)).outcome is EditOutcome.APPLIED
        assert not (ws / "alias").is_symlink() and (ws / "real" / "b.txt").exists()
        linked = at(tmp_path / "ws-link")  # a root given through a link
        assert (await apply(api, insert(under(linked, "real/b.txt"), "y"), root=linked)).outcome is EditOutcome.APPLIED
        assert (ws / "real" / "b.txt").read_text() == "yxb"


@pytest.mark.security
@async_test
async def test_symlink_swapped_in_after_check_aborts(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "d/x.txt": "x"})
    ws, outside = Path(str(root.path)), tmp_path / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("o")
    async with core(setup) as (api, d):
        assert d is not None
        write = insert(under(root, "d/x.txt"), "x")
        task, _ = await asking(api, DeleteFile(location=under(root, "a.txt")), write, root=root)
        (ws / "d" / "x.txt").unlink()
        (ws / "d").rmdir()
        (ws / "d").symlink_to(outside, target_is_directory=True)  # while the user is asked
        await d.press("RET")
        report = await finish(task)
        assert (report.outcome, report.failed) == (EditOutcome.ABORTED, write)
        assert (outside / "x.txt").read_text() == "o"


class _OtherHost(FakeHost):
    @property
    def id(self) -> HostId:
        return HostId("other")

    async def watch(self, path: PurePosixPath) -> AsyncIterator[FsChange]:
        await asyncio.Event().wait()
        yield FsChange(path, ChangeKind.MODIFIED)

    async def connect_tcp(self, port: int) -> ByteStream:
        raise NotImplementedError

    async def close(self) -> None:
        pass

    async def closed(self) -> str:
        await asyncio.Event().wait()
        return ""


@pytest.mark.security
@async_test
async def test_other_host_refused(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    same_path = str(root.path / "a.txt")
    host = _OtherHost({"/": None, str(root.path.parent): None, str(root.path): None, same_path: b"remote"})

    class Factory:
        async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
            return host

    def with_host(api: UserApi) -> None:
        setup(api)
        api.provide_hosts("t-other", Factory())
        api.values.set(HOSTS, {"other": {"type": "t-other"}})

    async with core(with_host) as (api, _):
        remote = Location(HostId("other"), PurePosixPath(same_path))  # same path, other Host
        for op in (insert(remote, "x"), DeleteFile(location=remote)):
            refused(await apply(api, op, root=root, confirm_in=view(api)), op)
        local_op = insert(under(root, "a.txt"), "x")
        refused(await apply(api, local_op, root=Location(HostId("other"), root.path)), local_op)
        assert host.tree[PurePosixPath(same_path)] == b"remote" and disk(under(root, "a.txt")) == "a"


@pytest.mark.security
@async_test
async def test_stale_version_refused(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "b.txt": "b"})
    async with core(setup) as (api, _):
        a = await opened(api, under(root, "a.txt"))
        old = a.version
        edit(a, START, "typed ")
        stale = insert(a.location, "x", version=old)  # type: ignore[arg-type]
        refused(await apply(api, insert(under(root, "b.txt"), "y"), stale, root=root), stale)
        assert str(a.text) == "typed a" and disk(under(root, "b.txt")) == "b"
        assert api.buffers.find(under(root, "b.txt")) is None


@pytest.mark.security
@async_test
async def test_delete_modified_open_buffer_refused(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "d/x.txt": "x"})
    async with core(setup) as (api, _):
        a = await opened(api, under(root, "a.txt"), modified=True)
        x = await opened(api, under(root, "d/x.txt"), modified=True)
        for op in (DeleteFile(location=under(root, "a.txt")), DeleteFile(location=under(root, "d"), recursive=True)):
            refused(await apply(api, op, root=root, confirm_in=view(api)), op)
            assert client(api).prompt.active is None  # refused before asking
        assert disk(under(root, "a.txt")) == "a" and disk(under(root, "d/x.txt")) == "x"
        assert api.buffers.find(under(root, "a.txt")) is a and api.buffers.find(under(root, "d/x.txt")) is x
        assert a.modified and x.modified


@pytest.mark.security
@async_test
async def test_overwrite_counts_as_delete(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "b.txt": "b"})
    a, b = under(root, "a.txt"), under(root, "b.txt")
    async with core(setup) as (api, d):
        assert d is not None
        await opened(api, b, modified=True)
        for op in (RenameFile(source=a, target=b, exists=IfExists.OVERWRITE),
                   CreateFile(location=b, exists=IfExists.OVERWRITE)):
            refused(await apply(api, op, root=root, confirm_in=view(api)), op)
        assert (disk(a), disk(b)) == ("a", "b")

        buffer = api.buffers.find(b)
        assert buffer is not None
        api.buffers.close(buffer)  # not open now: overwriting it asks, as a delete would
        task, active = await asking(api, RenameFile(source=a, target=b, exists=IfExists.OVERWRITE), root=root)
        assert str(b.path) in active.label and active.answerer == USER
        await d.press("RET")
        assert (await finish(task)).outcome is EditOutcome.APPLIED
        assert (disk(a), disk(b)) == (None, "a")


# --- applying --------------------------------------------------------------------------


@async_test
async def test_abort_stops_at_first_failure(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "c.txt": "c", "d.txt": "d"})
    async with core(setup) as (api, _):
        first, failing, last = (insert(under(root, "a.txt"), "x"), CreateFile(location=under(root, "c.txt")),
                                insert(under(root, "d.txt"), "y"))
        report = await apply(api, first, failing, last, root=root)
        assert (report.outcome, report.done, report.failed) == (EditOutcome.ABORTED, (first,), failing)
        assert report.reason
        assert (disk(under(root, "a.txt")), disk(under(root, "c.txt")), disk(under(root, "d.txt"))) == (
            "xa", "c", "d")  # no rollback, nothing after


@async_test
async def test_one_undo_step_per_buffer(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    async with core(setup) as (api, _):
        a = await opened(api, under(root, "a.txt"))
        report = await apply(api, insert(under(root, "a.txt"), "1", a.version),
                             insert(under(root, "a.txt"), "2"), root=root)
        assert report.outcome is EditOutcome.APPLIED
        assert str(a.text) == "21a"
        assert a.undo() and str(a.text) == "a"
        assert not a.undo()


@async_test
async def test_joins_command_run_group(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    reports: list[EditReport] = []

    async def run(api: UserApi) -> None:
        @command("t-edit-and-apply")
        async def both(ctx: CommandContext) -> None:
            buffer = api.buffers.find(under(root, "a.txt"))
            assert buffer is not None
            edit(buffer, START, "own ")
            reports.append(await api.service(WorkspaceEdits).apply(
                WorkspaceEdit((insert(under(root, "a.txt"), "applied "),)), root=root, title=TITLE,
                confirm_in=ctx.view))

        api.register_command(both)

    async with core(setup) as (api, _):
        await run(api)
        a = await opened(api, under(root, "a.txt"))
        await api.commands.run("t-edit-and-apply")
        assert [r.outcome for r in reports] == [EditOutcome.APPLIED]
        assert str(a.text) == "applied own a"
        assert a.undo() and str(a.text) == "a"


@async_test
async def test_unopened_file_saved_and_stays_open(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    async with core(setup) as (api, _):
        location = under(root, "a.txt")
        report = await apply(api, insert(location, "x"), CreateFile(location=under(root, "new.txt")), root=root)
        assert report.outcome is EditOutcome.APPLIED and report.saved == (location,)
        assert disk(location) == "xa" and disk(under(root, "new.txt")) == ""
        b = api.buffers.find(location)
        assert b is not None and str(b.text) == "xa" and not b.modified


@async_test
async def test_columns_in_units(tmp_path: Path) -> None:
    """Columns counted in UTF-8 or UTF-16 units land on the same text, in
    an open Buffer or in a file the applier opens."""
    line = "é🙂x = 1\n"  # x: code point 2, UTF-16 unit 3, UTF-8 byte 6
    root = files(tmp_path, {"open.txt": line, "closed.txt": line})
    cases = {"open.txt": (PositionEncoding.UTF16, 3), "closed.txt": (PositionEncoding.UTF8, 6)}
    async with core(setup) as (api, _):
        await opened(api, under(root, "open.txt"))
        ops = [TextFileEdit(location=under(root, name), version=None, units=units,
                            edits=(TextEdit(Range(Position(0, col), Position(0, col + 1)), "y"),))
               for name, (units, col) in cases.items()]
        report = await apply(api, *ops, root=root)
        assert report.outcome is EditOutcome.APPLIED
        for name in cases:
            b = api.buffers.find(under(root, name))
            assert b is not None and str(b.text) == "é🙂y = 1\n"
        assert disk(under(root, "closed.txt")) == "é🙂y = 1\n"


@async_test
async def test_rename_moves_open_buffer_unsaved(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "d/x.txt": "x"})
    async with core(setup) as (api, _):
        a = await opened(api, under(root, "a.txt"), modified=True)
        x = await opened(api, under(root, "d/x.txt"), modified=True)
        report = await apply(api, RenameFile(source=under(root, "a.txt"), target=under(root, "b.txt")),
                             RenameFile(source=under(root, "d"), target=under(root, "e")), root=root)
        assert report.outcome is EditOutcome.APPLIED and report.saved == ()
        assert (a.location, x.location) == (under(root, "b.txt"), under(root, "e/x.txt"))
        assert a.modified and str(a.text) == "unsaved a" and x.modified
        assert (disk(under(root, "a.txt")), disk(under(root, "b.txt")), disk(under(root, "e/x.txt"))) == (
            None, "a", "x")
        await api.buffers.save(a)
        assert disk(under(root, "b.txt")) == "unsaved a"


@async_test
async def test_refusal_says_why_and_changes_nothing(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    async with core(setup) as (api, _):
        edits = api.service(WorkspaceEdits)
        fine = WorkspaceEdit((insert(under(root, "a.txt"), "x"),))
        outside = WorkspaceEdit((insert(under(root.parent, "b.txt"), "x"),))
        assert await edits.refusal(fine, root=root) is None
        assert "outside" in (await edits.refusal(outside, root=root) or "")
        assert disk(under(root, "a.txt")) == "a" and api.buffers.find(under(root, "a.txt")) is None


# --- confirming deletes ------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_delete_asks_user_once_listing_paths(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "d/b.txt": "b", "c.txt": "c"})
    async with core(setup) as (api, d):
        assert d is not None
        task, active = await asking(
            api, DeleteFile(location=under(root, "a.txt")), insert(under(root, "c.txt"), "x"),
            DeleteFile(location=under(root, "d"), recursive=True), root=root)
        assert active.answerer == USER
        assert TITLE in active.label
        assert str(under(root, "a.txt").path) in active.label and str(under(root, "d").path) in active.label
        assert disk(under(root, "a.txt")) == "a"  # nothing done before the answer
        await d.press("RET")  # yes
        report = await finish(task)
        assert report.outcome is EditOutcome.APPLIED
        assert (disk(under(root, "a.txt")), disk(under(root, "d/b.txt")), disk(under(root, "c.txt"))) == (
            None, None, "xc")


@pytest.mark.security
@async_test
async def test_agent_cannot_answer_delete(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    async with core(setup) as (api, d):
        assert d is not None
        task, active = await asking(api, DeleteFile(location=under(root, "a.txt")), root=root)
        assert active.answerer == USER
        session = api.child("session-1", label="Agent", agent_session=True)
        prompt = client(api).prompt
        with session.acting():
            prompt.accept()
        await asyncio.sleep(0.05)
        assert not task.done() and prompt.active is not None
        await d.press("C-g")
        refused(await finish(task))
        assert disk(under(root, "a.txt")) == "a"


@pytest.mark.security
@async_test
async def test_no_confirm_view_refuses_delete(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "b.txt": "b"})
    async with core(setup) as (api, _):
        for op in (DeleteFile(location=under(root, "a.txt")),
                   CreateFile(location=under(root, "b.txt"), exists=IfExists.OVERWRITE)):
            refused(await apply(api, insert(under(root, "b.txt"), "x"), op, root=root, confirm_in=None))
        assert (disk(under(root, "a.txt")), disk(under(root, "b.txt"))) == ("a", "b")


@pytest.mark.security
@async_test
async def test_unattended_refuses_delete(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    reports: list[EditReport] = []

    async with core(setup) as (api, _):
        @command("t-delete")
        async def delete(ctx: CommandContext) -> None:
            reports.append(await api.service(WorkspaceEdits).apply(
                WorkspaceEdit((DeleteFile(location=under(root, "a.txt")),)), root=root, title=TITLE,
                confirm_in=ctx.view))

        api.register_command(delete)
        await asyncio.wait_for(api.commands.run("t-delete", unattended=True), 2)
        [report] = reports
        refused(report)
        assert disk(under(root, "a.txt")) == "a"


@pytest.mark.security
@async_test
async def test_declined_refuses(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a"})
    async with core(setup) as (api, d):
        assert d is not None
        for answer in ("C-n RET", "C-g"):  # no, then cancel
            task, _ = await asking(api, DeleteFile(location=under(root, "a.txt")), root=root)
            await d.press(answer)
            refused(await finish(task))
        assert disk(under(root, "a.txt")) == "a"


@async_test
async def test_delete_closes_open_buffers(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "d/x.txt": "x", "keep.txt": "k"})
    async with core(setup) as (api, d):
        assert d is not None
        await opened(api, under(root, "a.txt"))
        await opened(api, under(root, "d/x.txt"))
        keep = await opened(api, under(root, "keep.txt"))
        task, _ = await asking(api, DeleteFile(location=under(root, "a.txt")),
                               DeleteFile(location=under(root, "d"), recursive=True), root=root)
        await d.press("RET")
        assert (await finish(task)).outcome is EditOutcome.APPLIED
        assert api.buffers.find(under(root, "a.txt")) is None and api.buffers.find(under(root, "d/x.txt")) is None
        assert api.buffers.find(under(root, "keep.txt")) is keep


@async_test
async def test_unlisted_buffers_follow_rename_and_delete(tmp_path: Path) -> None:
    root = files(tmp_path, {"d/x.txt": "x", "e/y.txt": "y"})
    async with core(setup) as (api, d):
        assert d is not None
        hidden = []
        for name in ("d/x.txt", "e/y.txt"):
            b = api.buffers.create(name, listed=False)
            await api.buffers.save(b, to=under(root, name), force=True)
            hidden.append(b)
        moved, deleted = hidden
        report = await apply(api, RenameFile(source=under(root, "d"), target=under(root, "m")), root=root)
        assert report.outcome is EditOutcome.APPLIED and moved.location == under(root, "m/x.txt")
        task, _ = await asking(api, DeleteFile(location=under(root, "e"), recursive=True), root=root)
        await d.press("RET")
        assert (await finish(task)).outcome is EditOutcome.APPLIED
        assert api.buffers.get(deleted.id) is None and api.buffers.get(moved.id) is moved


# --- reporting ---------------------------------------------------------------------------


@async_test
async def test_summary_notification_levels(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "c.txt": "c"})
    async with core(setup) as (api, _):
        def last() -> tuple[Level, str]:
            n = api.notifications.history()[-1]
            return n.level, "".join(r.text for r in n.body) + (n.title or "")

        await apply(api, insert(under(root, "a.txt"), "x"), root=root)
        level, text = last()
        assert level is Level.INFO and "a.txt" in text

        await apply(api, insert(at(tmp_path / "out.txt"), "x"), root=root)  # refused
        level, _ = last()
        assert level is Level.WARNING

        await apply(api, CreateFile(location=under(root, "c.txt")), root=root)  # exists: aborted
        level, text = last()
        assert level is Level.WARNING and "c.txt" in text


@async_test
async def test_events_caused_by_run(tmp_path: Path) -> None:
    root = files(tmp_path, {"a.txt": "a", "b.txt": "b"})
    invocations: list[EventId] = []

    async with core(setup) as (api, _):
        @command("t-apply")
        async def run(ctx: CommandContext) -> None:
            invocations.append(ctx.invocation)
            await api.service(WorkspaceEdits).apply(
                WorkspaceEdit((insert(under(root, "a.txt"), "x"), insert(under(root, "b.txt"), "y"))),
                root=root, title=TITLE, confirm_in=ctx.view)

        api.register_command(run)
        a = await opened(api, under(root, "a.txt"))
        await api.commands.run("t-apply")
        [invocation] = invocations

        def chains(record: EventRecord[Any]) -> bool:
            cause = record.cause
            while cause is not None:
                if cause == invocation:
                    return True
                found = api.events.get(cause)
                cause = found.cause if found is not None else None
            return False

        changed = [r for r in logged(api, BufferChanged) if r.event.buffer == a.id]
        saved = [r for r in logged(api, BufferSaved) if r.event.location == under(root, "b.txt")]
        assert changed and saved
        assert all(chains(r) for r in (*changed, *saved))
