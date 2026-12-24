"""A Buffer's effective Workspace (``Buffer.workspace_binding``): CHOSEN,
then OWN, then ADOPTED from what it was opened from, else None; derived
again when a Workspace opens, when markers come or go and when the Buffer
moves."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path, PurePosixPath
from typing import ClassVar, cast

import pytest

from kelpye.interfaces.config.scope import ScopeKind
from kelpye.interfaces.hosts.host import Host, HostUnavailable
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace, WorkspaceBinding, WorkspaceReasonKind
from kelpye.interfaces.runtime.events import BufferCreated, BufferWorkspaceChanged, EventRecord
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from tests.unit.interfaces.harness import async_test, core, file, logged, workspace
from tests.unit.interfaces.ui.ui_helpers import until

CHOSEN, OWN, ADOPTED = WorkspaceReasonKind.CHOSEN, WorkspaceReasonKind.OWN, WorkspaceReasonKind.ADOPTED


def at(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(str(path)))


def binding(b: Buffer) -> WorkspaceBinding:
    assert b.workspace_binding is not None
    return b.workspace_binding


async def in_workspace(api: UserApi, tmp_path: Path, name: str = "src/a.py") -> tuple[Buffer, Workspace]:
    root = workspace(tmp_path)
    b = await api.buffers.open(file(root, name))
    return b, Workspace(at(root))


@async_test
async def test_a_file_in_a_workspace_is_own_through_its_directory(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        b, ws = await in_workspace(api, tmp_path)
        assert b.workspace_binding == WorkspaceBinding(ws, OWN, b.directory)


@async_test
async def test_a_file_in_no_workspace_opened_without_context_has_none(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "loose/x.py"))
        assert b.workspace_binding is None


@async_test
async def test_opened_from_a_buffer_adopts_its_workspace_and_via(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=a)
        assert b.workspace_binding == WorkspaceBinding(ws, ADOPTED, a.directory, a.location)


@async_test
async def test_opened_in_a_workspace_adopts_it_through_its_root(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        _, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=ws)
        assert b.workspace_binding == WorkspaceBinding(ws, ADOPTED, ws.root, None)


@async_test
async def test_a_context_never_overrides_the_workspace_a_file_lies_in(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, _ = await in_workspace(api, tmp_path)
        other = workspace(tmp_path / "other")
        b = await api.buffers.open(file(other, "b.py"), context=a)
        assert binding(b).kind is OWN and binding(b).workspace == Workspace(at(other))


@pytest.mark.security
@async_test
async def test_nothing_is_adopted_from_another_host(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        elsewhere = Workspace(Location(HostId("t-other"), PurePosixPath("/srv/p")))
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=elsewhere)
        assert b.workspace_binding is None


@async_test
async def test_a_context_with_no_binding_adopts_nothing(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a = await api.buffers.open(file(tmp_path, "loose/a.py"))
        b = await api.buffers.open(file(tmp_path, "loose/b.py"), context=a)
        assert b.workspace_binding is None


@async_test
async def test_a_context_fills_in_an_open_buffer_only_while_it_has_none(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        loose = file(tmp_path, "loose/x.py")
        b = await api.buffers.open(loose)  # a preview, say
        assert b.workspace_binding is None
        assert await api.buffers.open(loose, context=a) is b
        assert b.workspace_binding == WorkspaceBinding(ws, ADOPTED, a.directory, a.location)
        [changed] = [r.event for r in logged(api, BufferWorkspaceChanged) if r.event.buffer == b.id]
        assert (changed.binding, changed.previous) == (b.workspace_binding, None)
        elsewhere = Workspace(at(tmp_path / "loose"))
        await api.buffers.open(loose, context=elsewhere)
        assert binding(b).referrer == a.location  # an earlier ADOPTED stays
        assert a.location is not None
        await api.buffers.open(a.location, context=elsewhere)
        assert binding(a).kind is OWN


@async_test
async def test_a_chain_of_references_keeps_the_first_via(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "lib1/b.py"), context=a)
        c = await api.buffers.open(file(tmp_path, "lib2/c.py"), context=b)
        assert c.workspace_binding == WorkspaceBinding(ws, ADOPTED, a.directory, b.location)


@async_test
async def test_opening_a_workspace_turns_adopted_into_own(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, _ = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=a)
        previous = b.workspace_binding
        opened = await api.workspaces.open(at(tmp_path / "loose"))
        assert b.workspace_binding == WorkspaceBinding(opened, OWN, b.directory)
        changed = logged(api, BufferWorkspaceChanged)[-1].event
        assert (changed.buffer, changed.binding, changed.previous) == (b.id, b.workspace_binding, previous)


@async_test
async def test_trust_is_no_input(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=a)
        before = (a.workspace_binding, b.workspace_binding)
        await api.workspaces.trust(ws.root, TrustSource.COMMAND)
        await api.workspaces.untrust(ws.root)
        assert (a.workspace_binding, b.workspace_binding) == before
        assert logged(api, BufferWorkspaceChanged) == []


@async_test
async def test_saved_out_of_its_workspace_a_buffer_keeps_it_as_adopted_by_no_reference(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        await api.buffers.save(a, to=file(tmp_path, "loose/a.py"))
        assert a.workspace_binding == WorkspaceBinding(ws, ADOPTED, at(tmp_path / "ws" / "src"))
        changed = logged(api, BufferWorkspaceChanged)[-1].event
        assert changed.previous is not None and changed.previous.kind is OWN


@async_test
async def test_moved_into_a_workspace_a_buffer_is_own(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        _, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=ws)
        assert b.location is not None
        await api.buffers.move(b.location, at(tmp_path / "ws" / "x.py"))
        assert b.workspace_binding == WorkspaceBinding(ws, OWN, ws.root)


@async_test
async def test_a_buffer_without_a_file_is_own_from_its_directory_as_it_moves(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        _, ws = await in_workspace(api, tmp_path)
        owner = api.child("t-owner")
        with owner.acting():
            term = api.buffers.create("t-term", directory=at(tmp_path / "ws" / "src"))
            assert term.workspace_binding == WorkspaceBinding(ws, OWN, term.directory)
            api.buffers.set_directory(term, at(tmp_path))
        assert term.workspace_binding is None
        changed = logged(api, BufferWorkspaceChanged)[-1].event
        assert changed.buffer == term.id and changed.binding is None
        assert api.buffers.create("t-home").workspace_binding is None


@async_test
async def test_chosen_wins_and_clearing_derives_again(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        (tmp_path / "other").mkdir()
        other = await api.workspaces.open(at(tmp_path / "other"))
        api.buffers.set_workspace(a, other)
        assert a.workspace_binding == WorkspaceBinding(other, CHOSEN, other.root)
        await api.buffers.save(a, to=file(tmp_path, "elsewhere/a.py"))
        assert binding(a).kind is CHOSEN  # a choice outlives a move
        api.buffers.set_workspace(a, None)
        assert a.workspace_binding is None  # it lies in no Workspace now
        kinds = [(c.previous.kind if c.previous else None, c.binding.kind if c.binding else None)
                 for c in (r.event for r in logged(api, BufferWorkspaceChanged))]
        assert kinds == [(OWN, CHOSEN), (CHOSEN, None)]
        with pytest.raises(ValueError):
            api.buffers.set_workspace(a, Workspace(Location(HostId("t-other"), PurePosixPath("/p"))))
        api.buffers.set_workspace(a, ws)
        assert a.workspace_binding == WorkspaceBinding(ws, CHOSEN, ws.root)


# --- markers that come and go on disk ----------------------------------------------------------


async def nested_project(api: UserApi, tmp_path: Path) -> tuple[Path, Workspace, Buffer]:
    """``outer/data`` is a trusted Workspace holding ``pyproject.toml`` and
    ``analysis.py``; ``outer`` was seen without a marker."""
    outer = tmp_path / "outer"
    (outer / "data" / ".git").mkdir(parents=True)
    file(outer, "data/pyproject.toml")
    main = await api.buffers.open(file(outer, "data/main.py"))
    ws = binding(main).workspace
    assert ws == Workspace(at(outer / "data"))
    await api.workspaces.trust(ws.root, TrustSource.COMMAND)
    file(outer, "data/analysis.py")
    return outer, ws, main


def move_up(outer: Path, *names: str) -> None:
    for name in names:
        (outer / "data" / name).rename(outer / name)


@pytest.mark.security
@async_test
async def test_a_project_moved_up_is_the_workspace_of_a_file_opened_there(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        outer, ws, main = await nested_project(api, tmp_path)
        move_up(outer, "analysis.py", "pyproject.toml")
        b = await api.buffers.open(at(outer / "analysis.py"), context=ws)
        assert b.workspace_binding == WorkspaceBinding(Workspace(at(outer)), OWN, at(outer))
        assert binding(main).workspace == ws  # still marked by .git
        assert api.workspaces.trust_of(at(outer)) is None  # a marker grants nothing


@async_test
async def test_reopening_an_open_adopted_file_finds_its_new_workspace(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        outer, ws, _ = await nested_project(api, tmp_path)
        move_up(outer, "analysis.py")
        b = await api.buffers.open(at(outer / "analysis.py"), context=ws)
        assert binding(b).kind is ADOPTED
        move_up(outer, "pyproject.toml")
        assert await api.buffers.open(at(outer / "analysis.py"), context=ws) is b
        assert b.workspace_binding == WorkspaceBinding(Workspace(at(outer)), OWN, at(outer))


@pytest.mark.security
@async_test
async def test_a_reopened_loose_file_is_never_adopted_past_its_new_workspace(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        outer, ws, _ = await nested_project(api, tmp_path)
        move_up(outer, "analysis.py")
        b = await api.buffers.open(at(outer / "analysis.py"))
        assert b.workspace_binding is None
        move_up(outer, "pyproject.toml")
        await api.buffers.open(at(outer / "analysis.py"), context=ws)
        kinds = [r.event.binding.kind for r in logged(api, BufferWorkspaceChanged)
                 if r.event.buffer == b.id and r.event.binding is not None]
        assert kinds == [OWN]


@async_test
async def test_a_workspace_that_lost_its_markers_leaves_its_buffers_to_the_outer_one_or_none(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        outer, inner = tmp_path / "outer", tmp_path / "outer" / "inner"
        (inner / ".git").mkdir(parents=True)
        (outer / ".git").mkdir()
        a, b = await api.buffers.open(file(inner, "a.py")), await api.buffers.open(file(inner, "b.py"))
        (inner / ".git").rmdir()
        await api.buffers.open(at(inner / "a.py"))
        assert [binding(x).workspace for x in (a, b)] == [Workspace(at(outer))] * 2
        (outer / ".git").rmdir()
        await api.buffers.open(at(inner / "a.py"))
        assert (a.workspace_binding, b.workspace_binding) == (None, None)
        assert api.workspaces.all() == []


@async_test
async def test_explicit_and_chosen_workspaces_outlive_their_markers(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        loose = await api.buffers.open(file(tmp_path, "loose/x.py"))
        api.buffers.set_workspace(loose, ws)
        assert await api.workspaces.open(ws.root) == ws  # discovered already: explicit from now on
        (tmp_path / "ws" / ".git").rmdir()
        for b in (a, loose):
            assert b.location is not None
            await api.buffers.open(b.location)
        assert (binding(a).kind, binding(a).workspace) == (OWN, ws)
        assert (binding(loose).kind, binding(loose).workspace) == (CHOSEN, ws)


@async_test
async def test_an_open_buffer_is_returned_while_its_directory_cant_be_looked_at(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with core(attach=False) as (api, _):
        a, _ = await in_workspace(api, tmp_path)
        before = a.workspace_binding

        async def unavailable(id: HostId) -> Host:
            raise HostUnavailable("gone")

        monkeypatch.setattr(api.core.hosts, "get", unavailable)
        assert a.location is not None
        assert await api.buffers.open(a.location) is a
        assert a.workspace_binding == before


@async_test
async def test_a_marker_seen_counts_even_if_reading_the_config_files_fails(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with core(attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "loose/x.py"))
        file(tmp_path, "loose/pyproject.toml")

        async def fail(dir: Location) -> None:
            raise HostUnavailable("gone")

        monkeypatch.setattr(api.core.workspaces, "read_directories", fail)
        await api.buffers.open(at(tmp_path / "loose" / "x.py"))
        assert binding(b).workspace == Workspace(at(tmp_path / "loose"))


@async_test
async def test_a_buffer_closed_while_being_reopened_is_loaded_again(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, _ = await in_workspace(api, tmp_path)
        assert a.location is not None
        reopening = asyncio.ensure_future(api.buffers.open(a.location))
        await asyncio.sleep(0)
        api.buffers.close(a)
        again = await reopening
        assert again is not a and api.buffers.find(a.location) is again


class Bound(Extension):
    """Attached to Buffers with an effective Workspace; records what each saw."""

    name: ClassVar[str] = "t-bound"

    @dataclasses.dataclass(frozen=True)
    class Config:
        pass

    seen: ClassVar[list[WorkspaceBinding | None]] = []

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        Bound.seen.append(cast(Buffer, target).workspace_binding)


def with_bound(api: UserApi) -> None:
    Bound.seen = []
    api.register_extension(Bound)
    api.add_rule(ActivationRule("t-bound", Bound, ScopeKind.BUFFER,
                                lambda t: cast(Buffer, t).workspace_binding is not None))


@async_test
async def test_created_subscribers_and_rules_see_the_binding(tmp_path: Path) -> None:
    seen: list[WorkspaceBinding | None] = []
    async with core(with_bound, attach=False) as (api, _):
        api.subscribe(BufferCreated, lambda r: seen.append(_buffer(api, r).workspace_binding))
        a, _ = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=a)
        await until(lambda: len(seen) == 2)
        assert Bound.seen == [a.workspace_binding, b.workspace_binding]
        assert seen == Bound.seen


@async_test
async def test_rules_are_checked_again_when_the_binding_changes(tmp_path: Path) -> None:
    async with core(with_bound, attach=False) as (api, _):
        a, _ = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"))
        assert Bound.seen == [a.workspace_binding]
        await api.buffers.open(file(tmp_path, "loose/x.py"), context=a)
        assert Bound.seen == [a.workspace_binding, b.workspace_binding]


def _buffer(api: UserApi, record: EventRecord[BufferCreated]) -> Buffer:
    b = api.buffers.get(record.event.buffer)
    assert b is not None
    return b
