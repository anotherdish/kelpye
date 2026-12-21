"""A Buffer's effective Workspace (``Buffer.workspace_binding``): CHOSEN,
then OWN, then ADOPTED from what it was opened from, else None; derived
again when a Workspace opens and when the Buffer moves."""

from __future__ import annotations

import dataclasses
from pathlib import Path, PurePosixPath
from typing import ClassVar, cast

import pytest

from kelpye.interfaces.config.scope import ScopeKind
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
async def test_saved_out_of_its_workspace_a_buffer_keeps_it_as_adopted(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, ws = await in_workspace(api, tmp_path)
        before = a.location
        await api.buffers.save(a, to=file(tmp_path, "loose/a.py"))
        assert a.workspace_binding == WorkspaceBinding(ws, ADOPTED, at(tmp_path / "ws" / "src"), before)
        changed = logged(api, BufferWorkspaceChanged)[-1].event
        assert changed.previous is not None and changed.previous.kind is OWN


@async_test
async def test_moved_into_a_workspace_a_buffer_is_own(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        _, ws = await in_workspace(api, tmp_path)
        b = await api.buffers.open(file(tmp_path, "loose/x.py"), context=ws)
        await api.buffers.relocate(b, at(tmp_path / "ws" / "x.py"))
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


class Bound(Extension):
    """Attached to Buffers with an effective Workspace; records what each saw."""

    name: ClassVar[str] = "t-bound"

    @dataclasses.dataclass(frozen=True)
    class Config:
        pass

    seen: ClassVar[list[WorkspaceBinding | None]] = []

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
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
