"""Contract tests for ``Buffers`` (text/buffer.py): creating, opening,
saving, reverting and closing, through a core started with
``start_core(init=...)``. Files live under pytest's ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import dataclasses
from itertools import groupby
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, cast

import pytest

from kelpye.interfaces.config.scope import BufferScope, DirectoryScope, GlobalScope, directory
from kelpye.interfaces.core_settings import FILES_MAX_SIZE
from kelpye.interfaces.hosts.host import ChangeKind, FileTooLarge, WriteConflict
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    BufferClosed,
    BufferCreated,
    BufferMoved,
    BufferSaved,
    FileChangedOnDisk,
    FileMoved,
)
from kelpye.interfaces.runtime.extension import ActivationRule, ChildRegistrar, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.codec import Newline
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view import AtCorner, Corner
from tests.unit.interfaces.harness import async_test, core, edit, file, logged, register, view, workspace
from tests.unit.interfaces.ui.ui_helpers import until

ORIGIN = Position(0, 0)


def text(b: Buffer) -> str:
    return str(b.text)


def path_of(loc: Location) -> Path:
    return Path(loc.path)


# --- create ---------------------------------------------------------------------


@async_test
async def test_create_makes_names_unique() -> None:
    async with core() as (api, _):
        a = api.buffers.create("notes")
        b = api.buffers.create("notes")
        assert a.name == "notes"
        assert b.name == "notes<2>"
        assert a.location is None and a.codec is None


@async_test
async def test_named_finds_listed_and_unlisted_buffers_by_exact_name() -> None:
    async with core() as (api, _):
        a = api.buffers.create("notes")
        hidden = api.buffers.create("hidden", listed=False)
        assert api.buffers.named("notes") is a
        assert api.buffers.named("hidden") is hidden
        assert api.buffers.named("note") is None


@async_test
async def test_unlisted_buffer_is_left_out_of_all() -> None:
    async with core() as (api, _):
        listed = api.buffers.create("listed")
        hidden = api.buffers.create("hidden", listed=False)
        ids = [b.id for b in api.buffers.all()]
        assert listed.id in ids and hidden.id not in ids
        assert api.buffers.get(hidden.id) is not None
        every = [b.id for b in api.buffers.all(unlisted=True)]
        assert listed.id in every and hidden.id in every


@async_test
async def test_create_publishes_buffer_created() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        await api.commands.run(register(api, lambda: None, "t-noop"))
        assert [r for r in logged(api, BufferCreated) if r.event.buffer == b.id]


@async_test
async def test_created_buffer_is_owned_and_closes_with_its_owner() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*")
        assert b.owner == "user:gen"
        gen.close()
        assert api.buffers.get(b.id) is None
        await api.commands.run(register(api, lambda: None, "t-noop"))
        assert [r for r in logged(api, BufferClosed) if r.event.buffer == b.id]


@async_test
async def test_get_and_find() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        got = api.buffers.get(b.id)
        assert got is not None and got.id == b.id
        assert api.buffers.get(BufferId("no-such-buffer")) is None


# --- open -----------------------------------------------------------------------


@async_test
async def test_open_loads_a_file(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\ntwo\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert text(b) == "one\ntwo\n"
        assert b.location == loc
        assert b.owner is None
        assert not b.modified and not b.read_only
        assert b.disk_stat is not None
        assert b.codec is not None and b.codec.newline == Newline.LF
        found = api.buffers.find(loc)
        assert found is not None and found.id == b.id


@async_test
async def test_open_twice_concurrently_returns_one_buffer(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    async with core() as (api, _):
        a, b = await asyncio.gather(api.buffers.open(loc), api.buffers.open(loc))
        assert a.id == b.id
        assert (await api.buffers.open(loc)).id == a.id


@async_test
async def test_open_missing_file_gives_empty_buffer(tmp_path: Path) -> None:
    loc = Location.parse((tmp_path / "new.txt").as_uri())
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert text(b) == ""
        assert b.disk_stat is None
        assert not (tmp_path / "new.txt").exists()


@async_test
async def test_open_without_create_raises_for_a_missing_file_and_leaves_no_buffer(tmp_path: Path) -> None:
    loc = Location.parse((tmp_path / "missing.txt").as_uri())
    async with core() as (api, _):
        before = [b.id for b in api.buffers.all()]
        created = len(logged(api, BufferCreated))
        with pytest.raises(FileNotFoundError):
            await api.buffers.open(loc, create=False)
        assert api.buffers.find(loc) is None
        assert [b.id for b in api.buffers.all()] == before
        assert len(logged(api, BufferCreated)) == created
        assert not (tmp_path / "missing.txt").exists()


@async_test
async def test_open_without_create_loads_an_existing_file(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc, create=False)
        assert text(b) == "one\n" and b.location == loc


@async_test
async def test_open_without_create_returns_a_buffer_already_open_whatever_is_on_disk(tmp_path: Path) -> None:
    loc = Location.parse((tmp_path / "new.txt").as_uri())
    async with core() as (api, _):
        b = await api.buffers.open(loc)  # a new file, not on disk yet
        assert (await api.buffers.open(loc, create=False)).id == b.id


@async_test
async def test_open_without_create_still_raises_for_a_directory(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    async with core() as (api, _):
        with pytest.raises(IsADirectoryError):
            await api.buffers.open(Location.parse((tmp_path / "d").as_uri()), create=False)


@async_test
async def test_open_directory_raises(tmp_path: Path) -> None:
    (tmp_path / "d").mkdir()
    async with core() as (api, _):
        with pytest.raises(IsADirectoryError):
            await api.buffers.open(Location.parse((tmp_path / "d").as_uri()))


@async_test
async def test_open_large_file_needs_force(tmp_path: Path) -> None:
    loc = file(tmp_path, "big.txt", "x" * 100)
    async with core(lambda api: api.values.set(FILES_MAX_SIZE, 10)) as (api, _):
        with pytest.raises(FileTooLarge):
            await api.buffers.open(loc)
        assert api.buffers.find(loc) is None
        b = await api.buffers.open(loc, force_large=True)
        assert text(b) == "x" * 100


@pytest.mark.security
@async_test
async def test_undecodable_file_opens_read_only_and_cannot_be_saved_in_place(tmp_path: Path) -> None:
    raw = b"ok \xff\xfe bad\n"
    loc = file(tmp_path, "blob.txt", raw)
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert b.read_only
        assert b.codec is None
        assert "�" in text(b)
        b.set_read_only(False)
        edit(b, ORIGIN, "x")
        with pytest.raises(ValueError):
            await api.buffers.save(b)
        assert path_of(loc).read_bytes() == raw


@async_test
async def test_scope_holds_the_directory_chain_innermost_first(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    loc = file(root, "src/a.py", "")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        kinds = [kind for kind, _ in groupby(b.scope_path, key=type)]
        assert kinds == [BufferScope, DirectoryScope, BufferType, GlobalScope]
        dirs = [ref for ref in b.scope_path if isinstance(ref, DirectoryScope)]
        assert dirs[0] == directory(loc.host, loc.path.parent)
        assert dirs[-1] == directory(loc.host)  # the Host root is outermost
        paths = [ref.location.path for ref in dirs]
        assert all(outer in inner.parents for inner, outer in zip(paths, paths[1:]))
        assert b.containing_workspace is not None
        assert path_of(b.containing_workspace.root) == root


@async_test
async def test_file_buffer_directory_is_its_parent(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert b.directory == Location(loc.host, loc.path.parent)


@async_test
async def test_created_buffer_directory_defaults_to_local_host_home() -> None:
    async with core() as (api, _):
        home = (await api.host(LOCAL)).home
        b = api.buffers.create("b")
        assert b.directory == Location(LOCAL, home)
        dirs = [ref for ref in b.scope_path if isinstance(ref, DirectoryScope)]
        assert dirs[0] == directory(LOCAL, home) and dirs[-1] == directory(LOCAL)


@async_test
async def test_created_buffer_takes_given_directory(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    at = Location(LOCAL, PurePosixPath(str(root)))
    async with core() as (api, _):
        await api.workspaces.open(at)
        b = api.buffers.create("b", directory=at)
        assert b.directory == at
        assert next(ref for ref in b.scope_path if isinstance(ref, DirectoryScope)) == directory(LOCAL, str(root))
        assert b.containing_workspace is not None and path_of(b.containing_workspace.root) == root


@async_test
async def test_create_doesnt_discover_a_workspace(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    async with core() as (api, _):
        b = api.buffers.create("b", directory=Location(LOCAL, PurePosixPath(str(root))))
        assert b.containing_workspace is None and api.workspaces.all() == []


@async_test
async def test_scope_has_every_ancestor_directory_to_the_host_root() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b", directory=Location(LOCAL, PurePosixPath("/a/b")))
        dirs = [ref for ref in b.scope_path if isinstance(ref, DirectoryScope)]
        assert dirs == [directory(LOCAL, "/a/b"), directory(LOCAL, "/a"), directory(LOCAL)]


@async_test
async def test_set_directory_moves_scope_and_settings(tmp_path: Path) -> None:
    size = Setting("t.size", int, 1, "A test Setting.", read_at="buffer")
    async with core(lambda api: api.declare_setting(size)) as (api, _):
        api.in_scope(directory(LOCAL, str(tmp_path))).values.set(size, 2)
        owner = api.child("t-owner")
        with owner.acting():
            b = api.buffers.create("b")
            assert api.settings.get(size, b) == 1
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath(str(tmp_path / "sub"))))
        assert b.directory.path == PurePosixPath(str(tmp_path / "sub"))
        assert api.settings.get(size, b) == 2


def owned(api: UserApi | PluginApi, name: str = "b") -> tuple[ChildRegistrar, Buffer]:
    """A Buffer created by a child owner, which may move it."""
    owner = api.child(f"t-owner-{name}")
    with owner.acting():
        return owner, api.buffers.create(name)


@async_test
async def test_set_directory_publishes_buffer_moved_at_the_new_path(tmp_path: Path) -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        old, new = b.directory, Location(LOCAL, PurePosixPath(str(tmp_path)))
        with owner.acting():
            api.buffers.set_directory(b, new)
        await api.commands.run(register(api, lambda: None, "t-noop"))
        [rec] = [r for r in logged(api, BufferMoved) if r.event.buffer == b.id]
        assert (rec.event.directory, rec.event.previous_directory) == (new, old)
        assert rec.event.location is None and rec.event.previous_location is None
        assert rec.event.scope == b.scope_path and directory(LOCAL, str(tmp_path)) in rec.event.scope


@async_test
async def test_set_directory_to_the_current_directory_does_nothing() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        scope = b.scope_path
        with owner.acting():
            api.buffers.set_directory(b, b.directory)
        await api.commands.run(register(api, lambda: None, "t-noop"))
        assert b.scope_path == scope
        assert not [r for r in logged(api, BufferMoved) if r.event.buffer == b.id]


@async_test
async def test_set_directory_to_another_host_raises_value_error() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        before = b.directory
        with owner.acting(), pytest.raises(ValueError):
            api.buffers.set_directory(b, Location(HostId("t-other"), PurePosixPath("/")))
        assert b.directory == before


class DirExt(Extension):
    """Attached to Buffers in a ``t-sub`` directory; records its Config."""

    name: ClassVar[str] = "t-dir"

    @dataclasses.dataclass(frozen=True)
    class Config:
        size: int = 1

    built: ClassVar[list[int]] = []

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        DirExt.built.append(self.config.size)


def with_dir_ext(api: UserApi) -> None:
    DirExt.built = []
    api.register_extension(DirExt)
    api.add_rule(ActivationRule(
        "t-in-sub", DirExt, BufferScope,
        lambda t: cast(Buffer, t).directory.path.name == "t-sub",  # BUFFER rules get Buffers
    ))


@async_test
async def test_set_directory_reruns_rules_and_rebuilds_extensions_whose_config_changed(tmp_path: Path) -> None:
    sub, deeper = tmp_path / "t-sub", tmp_path / "t-sub" / "t-sub"
    async with core(with_dir_ext) as (api, _):
        size = api.settings.find("t-dir.size")
        assert size is not None
        api.in_scope(directory(LOCAL, str(deeper))).values.set(size, 5)
        owner, b = owned(api)
        with owner.acting():
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath(str(sub))))
        assert DirExt.built == [1]  # the rule matches now
        with owner.acting():
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath(str(deeper))))
        assert DirExt.built == [1, 5]  # still matches; its Config changed, so it was rebuilt
        with owner.acting():
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath(str(tmp_path))))
        assert [e for e, _, _ in api.extensions(b)] == []


@async_test
async def test_save_to_another_directory_publishes_buffer_moved(tmp_path: Path) -> None:
    (tmp_path / "t-sub").mkdir()
    loc = file(tmp_path, "a.txt", "x")
    to = Location(LOCAL, PurePosixPath(str(tmp_path / "t-sub" / "a.txt")))
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await api.buffers.save(b, to=to)
        assert b.directory == Location(LOCAL, PurePosixPath(str(tmp_path / "t-sub")))
        await api.commands.run(register(api, lambda: None, "t-noop"))
        [rec] = [r for r in logged(api, BufferMoved) if r.event.buffer == b.id]
        assert (rec.event.directory, rec.event.previous_directory) == (b.directory, loc.parent)
        assert (rec.event.location, rec.event.previous_location) == (to, loc)
        assert rec.event.scope == b.scope_path


@async_test
async def test_set_directory_on_file_buffer_raises_value_error(tmp_path: Path) -> None:
    async with core() as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.txt", ""))
        with pytest.raises(ValueError):
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath("/")))


@pytest.mark.security
@async_test
async def test_set_directory_by_non_owner_raises_permission_error() -> None:
    async with core() as (api, _):
        owner = api.child("t-owner")
        with owner.acting():
            b = api.buffers.create("b")
        before = b.directory
        with api.child("t-other").acting(), pytest.raises(PermissionError):
            api.buffers.set_directory(b, Location(LOCAL, PurePosixPath("/tmp")))
        assert b.directory == before


class Marker(Extension):
    name: ClassVar[str] = "marker"

    @dataclasses.dataclass(frozen=True)
    class Config:
        pass

    attached: ClassVar[list[str]] = []

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        Marker.attached.append(target.name)  # type: ignore[union-attr]


def with_marker(api: UserApi) -> None:
    Marker.attached = []
    api.register_extension(Marker)
    api.add_rule(ActivationRule.files("marker-py", Marker, "*.py"))


@async_test
async def test_activation_rules_run_before_open_returns(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.py", "")
    async with core(with_marker) as (api, _):
        b = await api.buffers.open(loc)
        assert Marker.attached == [b.name]


# --- save -----------------------------------------------------------------------


@async_test
async def test_save_writes_and_clears_modified(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "zero\n")
        assert b.modified
        await api.buffers.save(b)
        assert path_of(loc).read_text(encoding="utf-8") == "zero\none\n"
        assert not b.modified
        assert b.disk_stat is not None
        await api.commands.run(register(api, lambda: None, "t-noop"))
        assert [r for r in logged(api, BufferSaved) if r.event.buffer == b.id]


@async_test
async def test_modified_is_false_again_after_undoing_to_saved_text(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "y")
        assert b.modified
        b.undo()
        assert not b.modified


@async_test
async def test_buffer_without_location_is_never_modified() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        edit(b, ORIGIN, "y")
        assert not b.modified


@async_test
async def test_save_new_file_is_utf8_lf(tmp_path: Path) -> None:
    loc = Location.parse((tmp_path / "new.txt").as_uri())
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "é\nz\n")
        await api.buffers.save(b)
        assert (tmp_path / "new.txt").read_bytes() == "é\nz\n".encode()


@async_test
async def test_save_keeps_crlf(tmp_path: Path) -> None:
    loc = file(tmp_path, "w.txt", b"a\r\nb\r\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert text(b) == "a\nb\n"
        edit(b, Position(2, 0), "c\n")
        await api.buffers.save(b)
        assert path_of(loc).read_bytes() == b"a\r\nb\r\nc\r\n"


@async_test
async def test_save_without_location_raises_valueerror() -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            await api.buffers.save(api.buffers.create("b"))


@async_test
async def test_save_conflict_raises_and_force_overwrites(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "mine")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("theirs, and longer", encoding="utf-8")
        edit(b, ORIGIN, "+")
        with pytest.raises(WriteConflict):
            await api.buffers.save(b)
        assert path_of(loc).read_text(encoding="utf-8") == "theirs, and longer"
        await api.buffers.save(b, force=True)
        assert path_of(loc).read_text(encoding="utf-8") == "+mine"


@async_test
async def test_save_new_file_conflicts_if_it_appeared(tmp_path: Path) -> None:
    loc = Location.parse((tmp_path / "new.txt").as_uri())
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        (tmp_path / "new.txt").write_text("someone else", encoding="utf-8")
        edit(b, ORIGIN, "me")
        with pytest.raises(WriteConflict):
            await api.buffers.save(b)


@async_test
async def test_save_to_moves_the_buffer_and_reruns_rules(tmp_path: Path) -> None:
    target = Location.parse((tmp_path / "out.py").as_uri())
    async with core(with_marker) as (api, _):
        b = api.buffers.create("scratch-like", text="x = 1\n")
        await api.buffers.save(b, to=target)
        assert b.location == target
        assert (tmp_path / "out.py").read_text(encoding="utf-8") == "x = 1\n"
        assert Marker.attached == [b.name]
        found = api.buffers.find(target)
        assert found is not None and found.id == b.id


@async_test
async def test_save_to_a_location_open_in_another_buffer_raises(tmp_path: Path) -> None:
    taken = file(tmp_path, "taken.txt", "t")
    async with core() as (api, _):
        await api.buffers.open(taken)
        b = api.buffers.create("b", text="b")
        with pytest.raises(ValueError):
            await api.buffers.save(b, to=taken)
        assert path_of(taken).read_text(encoding="utf-8") == "t"


@async_test
async def test_save_to_publishes_moved_before_saved(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    to = Location(LOCAL, PurePosixPath(str(tmp_path / "b.txt")))
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await api.buffers.save(b, to=to)
        await api.commands.run(register(api, lambda: None, "t-noop"))
        events = [r.event for r in api.events.recent(limit=10**6)
                  if isinstance(r.event, (BufferMoved, BufferSaved)) and r.event.buffer == b.id]
        assert [type(e) for e in events] == [BufferMoved, BufferSaved]
        moved = events[0]
        assert isinstance(moved, BufferMoved)
        assert (moved.location, moved.previous_location) == (to, loc)
        assert moved.directory == moved.previous_directory == loc.parent


# --- move -----------------------------------------------------------------------


PYTHON = BufferType("python", "Python", parent=TEXT)


class _Types(Plugin):
    name: ClassVar[str] = "t-types"

    def activate(self, api: PluginApi) -> None:
        api.register_buffer_type(PYTHON)


def with_python(api: UserApi) -> None:
    api.enable(_Types)
    api.buffer_type_files(PYTHON, "*.py")
    with_marker(api)


def beside(loc: Location, name: str) -> Location:
    return Location(loc.host, loc.path.parent / name)


@async_test
async def test_move_renames_the_file_and_keeps_the_buffer_unsaved(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\n")
    to = beside(loc, "b.txt")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "zero\n")
        await api.buffers.move(loc, to)
        assert (b.location, b.name) == (to, "b.txt")
        assert api.buffers.find(to) is b and api.buffers.find(loc) is None
        assert not path_of(loc).exists()
        assert path_of(to).read_text(encoding="utf-8") == "one\n"
        assert b.modified
        await api.buffers.save(b)  # the move is no change on disk to conflict with
        assert path_of(to).read_text(encoding="utf-8") == "zero\none\n"
        assert b.undo() and text(b) == "one\n"
        await api.commands.run(register(api, lambda: None, "t-noop"))
        [moved] = [r.event for r in logged(api, FileMoved)]
        assert (moved.source, moved.target) == (loc, to)


@async_test
async def test_move_keeps_a_change_on_disk_a_conflict(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("changed elsewhere\n", encoding="utf-8")
        await api.buffers.move(loc, beside(loc, "b.txt"))
        with pytest.raises(WriteConflict):
            await api.buffers.save(b)


@async_test
async def test_move_is_no_change_on_disk(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "one\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await asyncio.sleep(0.05)
        await api.buffers.move(loc, beside(loc, "b.txt"))
        await asyncio.sleep(1.3)  # past the watch's poll
        assert b.disk_changed is None and logged(api, FileChangedOnDisk) == []


@async_test
async def test_move_directory_takes_the_buffers_beneath(tmp_path: Path) -> None:
    x = file(tmp_path, "d/sub/x.txt", "x")
    new = Location(LOCAL, PurePosixPath(str(tmp_path / "d" / "new.txt")))
    async with core() as (api, _):
        bx, bn = await api.buffers.open(x), await api.buffers.open(new)
        await api.buffers.move(x.parent.parent, Location(LOCAL, PurePosixPath(str(tmp_path / "e"))))
        assert [path_of(b.location) for b in (bx, bn) if b.location] == [tmp_path / "e/sub/x.txt", tmp_path / "e/new.txt"]


@async_test
async def test_move_a_file_never_saved_moves_only_its_buffer(tmp_path: Path) -> None:
    loc = Location(LOCAL, PurePosixPath(str(tmp_path / "new.txt")))
    taken = file(tmp_path, "taken.txt", "t")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        with pytest.raises(FileExistsError):
            await api.buffers.move(loc, taken)
        assert b.location == loc
        await api.buffers.move(loc, beside(loc, "other.txt"))
        assert b.location == beside(loc, "other.txt") and not path_of(b.location).exists()
        await api.buffers.save(b)
        assert path_of(b.location).exists()


@async_test
async def test_move_rechooses_type_and_rules(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "sub").mkdir(exist_ok=True)
    loc = file(tmp_path, "a.txt", "x = 1\n")
    to = Location(LOCAL, PurePosixPath(str(root / "sub" / "a.py")))
    async with core(with_python) as (api, _):
        b = await api.buffers.open(loc)
        assert b.type == TEXT and Marker.attached == []
        await api.buffers.move(loc, to)
        assert b.type == PYTHON
        assert Marker.attached == [b.name]
        assert b.directory == to.parent
        assert b.containing_workspace is not None and path_of(b.containing_workspace.root) == root


@async_test
async def test_move_refusals_change_nothing(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a")
    taken = file(tmp_path, "taken.txt", "t")
    closed = file(tmp_path, "closed.txt", "c")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(await api.buffers.open(taken), ORIGIN, "unsaved ")
        for to, overwrite, error in [
            (Location(HostId("t-other"), loc.path), False, ValueError),
            (taken, False, ValueError),
            (taken, True, ValueError),
            (closed, False, FileExistsError),
            (Location(LOCAL, loc.path.parent / "none" / "a.txt"), False, FileNotFoundError),
        ]:
            with pytest.raises(error):
                await api.buffers.move(loc, to, overwrite=overwrite)
        assert b.location == loc and [path_of(f).read_text() for f in (loc, taken, closed)] == ["a", "t", "c"]
        edit(b, ORIGIN, "z")
        await api.buffers.save(b)
        assert path_of(loc).read_text() == "za"


@async_test
async def test_move_overwrite_closes_the_replaced_buffer(tmp_path: Path) -> None:
    loc, taken = file(tmp_path, "a.txt", "a"), file(tmp_path, "taken.txt", "t")
    async with core() as (api, _):
        b, old = await api.buffers.open(loc), await api.buffers.open(taken)
        await api.buffers.move(loc, taken, overwrite=True)
        assert api.buffers.find(taken) is b and api.buffers.get(old.id) is None and b.name == "taken.txt"
        assert path_of(taken).read_text() == "a"


@async_test
async def test_buffer_moved_from_move_save_to_and_set_directory(tmp_path: Path) -> None:
    """Every way a Buffer moves publishes BufferMoved with both Locations and
    both directories, at the new Scope path."""
    (tmp_path / "sub").mkdir()
    a = file(tmp_path, "a.txt", "x")
    b_loc = Location(LOCAL, PurePosixPath(str(tmp_path / "b.txt")))
    c_loc = Location(LOCAL, PurePosixPath(str(tmp_path / "sub" / "c.txt")))
    sub = Location(LOCAL, PurePosixPath(str(tmp_path / "sub")))
    async with core() as (api, _):
        b = await api.buffers.open(a)
        await api.buffers.save(b, to=b_loc)
        scopes = [b.scope_path]
        await api.buffers.move(b_loc, c_loc)
        scopes.append(b.scope_path)
        owner, free = owned(api)
        home = free.directory
        with owner.acting():
            api.buffers.set_directory(free, sub)
        scopes.append(free.scope_path)
        await api.commands.run(register(api, lambda: None, "t-noop"))
        moved = [(r.event.buffer, r.event.location, r.event.previous_location,
                  r.event.directory, r.event.previous_directory) for r in logged(api, BufferMoved)]
        assert moved == [
            (b.id, b_loc, a, a.parent, a.parent),
            (b.id, c_loc, b_loc, sub, a.parent),
            (free.id, None, None, sub, home),
        ]
        assert [r.event.scope for r in logged(api, BufferMoved)] == scopes


# --- save transforms ------------------------------------------------------------


def appender(suffix: str, log: list[str]) -> Any:
    async def transform(b: Buffer) -> list[TextEdit]:
        log.append(text(b))
        end = Position(b.text.line_count - 1, len(b.text.line(b.text.line_count - 1)))
        return [TextEdit(Range(end, end), suffix)]

    return transform


@async_test
async def test_transforms_run_in_order_then_registration_order(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    seen: list[str] = []

    def setup(api: UserApi) -> None:
        api.add_save_transform(appender("C", seen), order=1)
        api.add_save_transform(appender("A", seen), order=0)
        api.add_save_transform(appender("B", seen), order=0)

    async with core(setup) as (api, _):
        b = await api.buffers.open(loc)
        await api.buffers.save(b)
        assert seen == ["x", "xA", "xAB"]
        assert path_of(loc).read_text(encoding="utf-8") == "xABC"


@async_test
async def test_transform_edits_form_one_undo_step(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")

    def setup(api: UserApi) -> None:
        api.add_save_transform(appender("A", []))
        api.add_save_transform(appender("B", []))

    async with core(setup) as (api, _):
        b = await api.buffers.open(loc)
        await api.buffers.save(b)
        assert text(b) == "xAB"
        assert b.undo()
        assert text(b) == "x"


@async_test
async def test_transform_edits_join_the_running_commands_group(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")

    def setup(api: UserApi) -> None:
        api.add_save_transform(appender("!", []))

    async with core(setup) as (api, _):
        b = await api.buffers.open(loc)

        async def edit_and_save() -> None:
            edit(b, ORIGIN, ">")
            await api.buffers.save(b)

        await api.commands.run(register(api, edit_and_save, "t-edit-save"))
        assert text(b) == ">x!"
        assert b.undo()
        assert text(b) == "x"


@async_test
async def test_failing_transform_stops_the_save(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")

    async def broken(b: Buffer) -> list[TextEdit]:
        raise RuntimeError("transform failed")

    async with core(lambda api: api.add_save_transform(broken)) as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "y")
        with pytest.raises(RuntimeError, match="transform failed"):
            await api.buffers.save(b)
        assert path_of(loc).read_text(encoding="utf-8") == "x"
        assert b.modified


@async_test
async def test_transform_edits_dropped_if_buffer_changed_while_awaiting(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow(b: Buffer) -> list[TextEdit]:
        started.set()
        await gate.wait()
        return [TextEdit(Range(ORIGIN, ORIGIN), "STALE")]

    async with core(lambda api: api.add_save_transform(slow)) as (api, _):
        b = await api.buffers.open(loc)
        saving = asyncio.create_task(api.buffers.save(b))
        await started.wait()
        edit(b, ORIGIN, "y")
        gate.set()
        await saving
        assert text(b) == "yx"
        assert path_of(loc).read_text(encoding="utf-8") == "yx"


# --- revert ---------------------------------------------------------------------


@async_test
async def test_revert_reloads_as_one_undoable_step(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\nb\nc\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("a\nB\nc\n", encoding="utf-8")
        await api.buffers.revert(b)
        assert text(b) == "a\nB\nc\n"
        assert not b.modified
        assert b.undo()
        assert text(b) == "a\nb\nc\n"


@async_test
async def test_revert_keeps_selections_outside_changed_lines(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\nb\nc\n")
    async with core() as (api, _):
        v = view(api)
        b = await api.buffers.open(loc)
        v.show(b)
        v.select(SelectionSet.cursor(Position(2, 1)))
        path_of(loc).write_text("a\nBBB\nc\n", encoding="utf-8")
        await api.buffers.revert(b)
        assert v.selections.main.head == Position(2, 1)


@async_test
async def test_revert_in_a_command_leaves_the_buffer_unmodified(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("b\n", encoding="utf-8")

        async def go() -> None:
            edit(b, ORIGIN, "x")  # an open Edit Group in the run
            await api.buffers.revert(b)

        await api.commands.run(register(api, go))
        assert text(b) == "b\n"
        assert not b.modified


# --- read_disk and sync -------------------------------------------------------------


@async_test
async def test_disk_text_is_the_text_last_loaded_or_saved(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert str(b.disk_text) == "a\n"
        edit(b, ORIGIN, "x")
        assert str(b.disk_text) == "a\n"
        await api.buffers.save(b)
        assert str(b.disk_text) == "xa\n"
        missing = await api.buffers.open(Location(loc.host, loc.path.parent / "new.txt"))
        assert missing.disk_text is None


@async_test
async def test_read_disk_changes_nothing_and_reports_a_missing_file(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("b\n", encoding="utf-8")
        disk = await api.buffers.read_disk(b)
        assert (disk.text, disk.codec) == ("b\n", b.codec)
        assert disk.stat is not None and disk.stat.size == 2
        assert text(b) == "a\n"
        path_of(loc).unlink()
        assert (await api.buffers.read_disk(b)).stat is None
        with pytest.raises(FileTooLarge):
            path_of(loc).write_text("abc", encoding="utf-8")
            await api.buffers.read_disk(b, max_bytes=1)


@async_test
async def test_sync_to_the_file_text_is_one_undo_step_by_core_disk(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\nb\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).write_text("a\nB\n", encoding="utf-8")
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, disk.text)
        assert text(b) == "a\nB\n" and str(b.disk_text) == "a\nB\n"
        assert b.disk_stat == disk.stat
        assert not b.modified
        changed = [r for r in logged(api, BufferChanged) if r.event.buffer == b.id]
        assert [r.source for r in changed] == ["core:disk"]
        assert b.undo()
        assert text(b) == "a\nb\n"
        assert b.modified


@async_test
async def test_sync_keeping_other_text_leaves_it_modified_and_the_next_save_overwrites(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "mine ")
        path_of(loc).write_text("theirs\n", encoding="utf-8")
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, str(b.text))
        assert text(b) == "mine a\n" and str(b.disk_text) == "theirs\n"
        assert b.modified
        assert b.undo()
        assert b.modified  # the file has moved on
        assert b.redo()
        await api.buffers.save(b)
        assert path_of(loc).read_text(encoding="utf-8") == "mine a\n"


@async_test
async def test_sync_to_a_deleted_file_keeps_the_base_and_save_recreates_it(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        path_of(loc).unlink()
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, str(b.text))
        assert b.disk_stat is None and str(b.disk_text) == "a\n"
        assert b.modified
        await api.buffers.save(b)
        assert path_of(loc).read_text(encoding="utf-8") == "a\n"


@async_test
async def test_sync_writes_a_read_only_undecodable_buffer(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.bin", b"\xff\xfe")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        assert b.read_only and b.codec is None
        path_of(loc).write_bytes(b"\xff\x00")
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, disk.text)
        assert text(b) == disk.text
        path_of(loc).write_text("ok\n", encoding="utf-8")
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, disk.text)
        assert text(b) == "ok\n" and not b.read_only and b.codec is not None


# --- watching ----------------------------------------------------------------------


@pytest.fixture
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    from kelpye.implementations.core import hosts

    monkeypatch.setattr(hosts, "POLL_INTERVAL", 0.01)


@async_test
async def test_an_outside_change_sets_disk_changed_and_sync_clears_it(tmp_path: Path, fast_polling: None) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        await asyncio.sleep(0.05)
        path_of(loc).write_text("bb\n", encoding="utf-8")
        await until(lambda: b.disk_changed is ChangeKind.MODIFIED)
        await until(lambda: bool(logged(api, FileChangedOnDisk)))
        assert logged(api, FileChangedOnDisk)[-1].event.change.kind is ChangeKind.MODIFIED
        disk = await api.buffers.read_disk(b)
        api.buffers.sync(b, disk, disk.text)
        assert b.disk_changed is None
        path_of(loc).unlink()
        await until(lambda: b.disk_changed is ChangeKind.DELETED)


@async_test
async def test_kelpyes_own_save_is_not_an_outside_change(tmp_path: Path, fast_polling: None) -> None:
    loc = file(tmp_path, "a.txt", "a\n")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        for i in range(5):
            edit(b, ORIGIN, str(i))
            await api.buffers.save(b)
            await asyncio.sleep(0.03)
        assert logged(api, FileChangedOnDisk) == [] and b.disk_changed is None


# --- listing and closing ----------------------------------------------------------


@async_test
async def test_all_lists_most_recently_shown_first() -> None:
    async with core() as (api, _):
        v = view(api)
        a = api.buffers.create("a")
        b = api.buffers.create("b")
        v.show(a)
        v.show(b)
        v.show(a)
        order = [x.id for x in api.buffers.all()]
        assert order.index(a.id) < order.index(b.id)


@async_test
async def test_close_switches_tree_views_and_closes_floats() -> None:
    async with core() as (api, _):
        client = api.active_client()
        assert client is not None
        v = client.view
        other = api.buffers.create("other")
        doomed = api.buffers.create("doomed")
        v.show(other)
        v.show(doomed)
        popup = client.layout.float(doomed, AtCorner(Corner.TOP_LEFT), max_width=10, max_height=3)
        api.buffers.close(doomed)
        assert api.buffers.get(doomed.id) is None
        assert v.buffer.id == other.id
        assert popup.id not in [f.id for f in client.layout.floats()]


@async_test
async def test_close_switches_to_the_most_recently_shown_listed_buffer() -> None:
    async with core() as (api, _):
        v = view(api)
        listed = api.buffers.create("listed")
        hidden = api.buffers.create("hidden", listed=False)
        doomed = api.buffers.create("doomed")
        v.show(listed)
        v.show(hidden)
        v.show(doomed)
        api.buffers.close(doomed)
        assert v.buffer.id == listed.id


@async_test
async def test_closing_the_last_buffer_shows_a_new_scratch() -> None:
    async with core() as (api, _):
        v = view(api)
        for b in list(api.buffers.all()):
            api.buffers.close(b)
        assert v.buffer.name == "*scratch*"
        assert v.buffer.owner is None


@async_test
async def test_close_discards_unsaved_changes(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "x")
    async with core() as (api, _):
        b = await api.buffers.open(loc)
        edit(b, ORIGIN, "y")
        api.buffers.close(b)
        assert api.buffers.find(loc) is None
        assert path_of(loc).read_text(encoding="utf-8") == "x"


@async_test
async def test_labelled_actor_may_close_its_own_buffer() -> None:
    async with core() as (api, _):
        agent = api.child("agent", label="Agent")
        with agent.acting():
            b = api.buffers.create("*agent*")
            api.buffers.close(b)
        assert api.buffers.get(b.id) is None
