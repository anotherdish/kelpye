"""The core's Workspace Commands (implementations/core/workspace_commands.py):
opening a Workspace and the one trust question it asks, Current from a
Buffer, a Buffer's chosen Workspace, the describe views and the trust
default for adopted Buffers."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.commands import (
    buffer_workspace_describe,
    buffer_workspace_set,
    workspace_current_from_buffer,
    workspace_favorite_toggle,
    workspace_open,
    workspace_select,
    workspace_trust,
    workspaces_show,
)
from kelpye.interfaces.core_settings import WORKSPACE_MARKERS, WORKSPACE_OPEN_COMMAND
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import CurrentReason, TrustSource, Workspace, WorkspaceReasonKind
from kelpye.interfaces.runtime.command import Unattended, command
from kelpye.interfaces.runtime.events import CurrentWorkspaceChanged
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.prompt import USER
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    async_test,
    core,
    editing,
    file,
    isolate_home,
    logged,
    prompted,
    view,
)
from tests.unit.interfaces.ui.ui_helpers import client

pytestmark = pytest.mark.security


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def project(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / ".git").mkdir(parents=True)
    return root


def setup(api: UserApi) -> None:
    editing(api)  # RET accepts, C-n moves
    api.values.set(WORKSPACE_MARKERS, (".git",))


async def answered(api: UserApi, d: Driver, run: asyncio.Future[Any], keys: str) -> Any:
    """Wait for ``run``'s prompt, answer it with ``keys`` and return its result."""
    await prompted(api)
    active = client(api).prompt.active
    assert active is not None and active.answerer == USER
    await d.press(keys)
    return await asyncio.wait_for(run, 5)


@async_test
async def test_open_asks_once_and_not_now_makes_it_current_untrusted(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(setup, hello=replace(HELLO, cwd=str(a))) as (api, d):
        assert d is not None
        run = asyncio.ensure_future(api.commands.run(workspace_open.with_args(root=str(b)), view=view(api)))
        assert await answered(api, d, run, "RET") == local(b).uri()  # not now
        ws = Workspace(local(b))
        assert client(api).workspace == ws and not api.workspaces.is_trusted(ws)
        assert logged(api, CurrentWorkspaceChanged)[-1].event.reason is CurrentReason.CHOSEN
        record = api.workspaces.records()[local(b)]
        assert record.last_visited is not None and record.trust is None
        # trusting it from the question; a trusted Workspace is opened without one
        run = asyncio.ensure_future(api.commands.run(workspace_open.with_args(root=str(a)), view=view(api)))
        await answered(api, d, run, "C-n RET")
        trust = api.workspaces.trust_of(local(a))
        assert trust is not None and trust.source is TrustSource.PROMPT
        await asyncio.wait_for(api.commands.run(workspace_open.with_args(root=str(a)), view=view(api)), 2)
        assert client(api).prompt.active is None


@async_test
async def test_home_can_be_opened_but_trust_isnt_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = isolate_home(monkeypatch, tmp_path)
    async with core(setup) as (api, _):
        assert await asyncio.wait_for(api.commands.run(workspace_open.with_args(root="~"), view=view(api)), 2) == local(home).uri()
        assert client(api).workspace == Workspace(local(home))
        assert api.workspaces.trust_of(local(home)) is None


@async_test
async def test_open_runs_unattended_without_asking_and_refuses_a_file(tmp_path: Path) -> None:
    b = project(tmp_path, "b")
    async with core(setup) as (api, _):
        await api.commands.run(workspace_open.with_args(root=str(b)), view=view(api), unattended=True)
        assert client(api).workspace == Workspace(local(b)) and not api.workspaces.is_trusted(Workspace(local(b)))
        f = file(tmp_path, "b/x.txt")
        with pytest.raises(NotADirectoryError):
            await api.commands.run(workspace_open.with_args(root=str(f.path)), view=view(api), unattended=True)


@async_test
async def test_current_from_buffer_takes_its_effective_workspace(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(setup, hello=replace(HELLO, cwd=str(a))) as (api, d):
        assert d is not None
        view(api).show(await api.buffers.open(file(b, "src/x.py")))
        assert client(api).workspace == Workspace(local(a))  # showing never moves it
        run = asyncio.ensure_future(api.commands.run(workspace_current_from_buffer, view=view(api)))
        assert await answered(api, d, run, "RET") == local(b).uri()  # not now
        assert client(api).workspace == Workspace(local(b))
        assert api.workspaces.records()[local(b)].last_visited is not None
        assert api.workspaces.trust_of(local(b)) is None


@async_test
async def test_select_is_open_without_the_open_command(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    ran: list[Location] = []

    @command("t-opened")
    async def t_opened() -> None:
        current = client(api).workspace
        assert current is not None
        ran.append(current.root)

    async with core(setup, hello=replace(HELLO, cwd=str(a))) as (api, d):
        assert d is not None
        api.register_command(t_opened)
        api.values.set(WORKSPACE_OPEN_COMMAND, "t-opened")
        before = view(api).buffer
        run = asyncio.ensure_future(api.commands.run(workspace_select.with_args(root=str(b)), view=view(api)))
        assert await answered(api, d, run, "C-n RET") == local(b).uri()  # trust it
        assert client(api).workspace == Workspace(local(b))
        assert logged(api, CurrentWorkspaceChanged)[-1].event.reason is CurrentReason.CHOSEN
        assert api.workspaces.trust_of(local(b)) is not None
        assert api.workspaces.records()[local(b)].last_visited is not None
        assert [n.text for n in api.notifications.history()] == [f"Current Workspace: {b}, now trusted"]
        assert ran == [] and view(api).buffer is before
        await asyncio.wait_for(api.commands.run(workspace_open.with_args(root=str(b)), view=view(api)), 2)
        assert ran == [local(b)]


@async_test
async def test_select_runs_unattended_without_asking_and_refuses_a_file(tmp_path: Path) -> None:
    b = project(tmp_path, "b")
    async with core(setup) as (api, _):
        await api.commands.run(workspace_select.with_args(root=str(b)), view=view(api), unattended=True)
        assert client(api).workspace == Workspace(local(b)) and api.workspaces.trust_of(local(b)) is None
        f = file(tmp_path, "b/x.txt")
        with pytest.raises(NotADirectoryError):
            await api.commands.run(workspace_select.with_args(root=str(f.path)), view=view(api), unattended=True)
        assert client(api).workspace == Workspace(local(b))


@async_test
async def test_choosing_an_untrusted_files_workspace_needs_the_user(tmp_path: Path) -> None:
    own, other = project(tmp_path, "own"), project(tmp_path, "other")
    async with core(setup) as (api, d):
        assert d is not None
        b = await api.buffers.open(file(own, "x.py"))
        view(api).show(b)
        with pytest.raises(Unattended):  # an agent's unattended run can't answer: refused
            await api.commands.run(buffer_workspace_set.with_args(root=str(other)), view=view(api), unattended=True)
        assert b.workspace_binding is not None and b.workspace_binding.kind is WorkspaceReasonKind.OWN
        run = asyncio.ensure_future(api.commands.run(buffer_workspace_set.with_args(root=str(other)), view=view(api)))
        assert await answered(api, d, run, "RET") == local(other).uri()  # yes
        assert b.workspace_binding is not None
        assert (b.workspace_binding.kind, b.workspace_binding.workspace) == (WorkspaceReasonKind.CHOSEN,
                                                                           Workspace(local(other)))
        await api.workspaces.untrust(local(other))  # a chosen binding outlives trust changes
        assert b.workspace_binding.kind is WorkspaceReasonKind.CHOSEN
        assert await api.commands.run(buffer_workspace_set.with_args(root=""), view=view(api), unattended=True) == local(own).uri()
        assert b.workspace_binding.kind is WorkspaceReasonKind.OWN


@async_test
async def test_choosing_for_a_trusted_files_buffer_asks_nothing(tmp_path: Path) -> None:
    own, other = project(tmp_path, "own"), project(tmp_path, "other")
    async with core(setup) as (api, _):
        await api.workspaces.trust(local(own), TrustSource.COMMAND)
        b = await api.buffers.open(file(own, "x.py"))
        view(api).show(b)
        await api.commands.run(buffer_workspace_set.with_args(root=str(other)), view=view(api), unattended=True)
        assert b.workspace_binding is not None and b.workspace_binding.kind is WorkspaceReasonKind.CHOSEN


@async_test
async def test_trust_defaults_to_an_adopted_buffers_workspace(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    async with core(setup) as (api, _):
        ws = await api.workspaces.open(local(a))
        lib = await api.buffers.open(file(tmp_path, "lib/y.py"), context=ws)
        assert lib.workspace_binding is not None and lib.workspace_binding.kind is WorkspaceReasonKind.ADOPTED
        view(api).show(lib)
        for already in (False, True):
            assert await api.commands.run(workspace_trust, view=view(api)) == {
                "root": local(a).uri(), "already_trusted": already, "covers_buffer": False}
        unserved = f"it serves y.py, whose own folder {tmp_path / 'lib'} isn't trusted"
        assert {n.text for n in api.notifications.history()} >= {
            f"Trusted {a}; {unserved}", f"{a} was already trusted; {unserved}"}
        assert api.workspaces.trust_of(local(tmp_path / "lib")) is None  # the file's own place isn't


@async_test
async def test_trust_after_a_project_moved_up_is_its_new_root_without_reopening(tmp_path: Path) -> None:
    inner = project(tmp_path, "outer/data")
    outer = inner.parent
    async with core(setup) as (api, _):
        ws = await api.workspaces.discover(local(inner))
        assert ws is not None
        await api.workspaces.trust(ws.root, TrustSource.COMMAND)
        b = await api.buffers.open(file(outer, "analysis.py"), context=ws)
        view(api).show(b)
        assert b.workspace_binding is not None and b.workspace_binding.kind is WorkspaceReasonKind.ADOPTED
        (inner / ".git").rename(outer / ".git")
        assert api.workspaces.trust_of(local(outer)) is None
        assert await api.commands.run(workspace_trust, view=view(api)) == {
            "root": local(outer).uri(), "already_trusted": False, "covers_buffer": True}
        assert b.workspace_binding.kind is WorkspaceReasonKind.OWN
        assert api.workspaces.trust_of(local(outer)) is not None


@async_test
async def test_the_current_workspace_outlives_its_markers(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    async with core(setup, hello=replace(HELLO, cwd=str(a))) as (api, _):
        b = await api.buffers.open(file(a, "x.py"))
        (a / ".git").rmdir()
        await api.buffers.open(local(a / "x.py"))
        assert b.workspace_binding is None
        assert client(api).workspace == Workspace(local(a))


@async_test
async def test_describe_buffer_workspace(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    async with core(setup) as (api, _):
        ref = await api.buffers.open(file(a, "main.py"))
        lib = await api.buffers.open(file(tmp_path, "lib/y.py"), context=ref)
        view(api).show(lib)
        data = await api.commands.run(buffer_workspace_describe, view=view(api), unattended=True)
        assert data["binding"] == {"kind": "adopted", "workspace": local(a).uri(), "via": local(a).uri(),
                                   "referrer": local(a / "main.py").uri()}
        assert (data["own_workspace"], data["own_trust"], data["binding_trust"]) == (None, None, None)
        assert (data["tools"], data["tools_asked"]) == ([], False)  # no Provider answers without lsp
        await api.commands.run(buffer_workspace_describe, view=view(api))
        shown = str(view(api).buffer.text)
        assert "Effective Workspace: adopted" in shown and "is the lsp Plugin enabled?" in shown


@async_test
async def test_workspaces_show(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(setup, hello=replace(HELLO, cwd=str(a))) as (api, _):
        await api.workspaces.trust(local(a), TrustSource.COMMAND)
        await api.commands.run(workspace_favorite_toggle, view=view(api))  # the Current one
        own = await api.buffers.open(file(a, "x.py"))
        lib = await api.buffers.open(file(tmp_path, "lib/y.py"), context=own)
        await api.buffers.open(file(b, "z.py"))
        data = await api.commands.run(workspaces_show, view=view(api))
        assert [(c["current"], c["reason"]) for c in data["clients"]] == [(local(a).uri(), "initial")]
        rows = {r["root"]: r for r in data["workspaces"]}
        assert rows[local(a).uri()]["trust"]["source"] == "command" and rows[local(a).uri()]["favorite"]
        assert rows[local(b).uri()]["trust"] is None
        assert [(x["name"], x["kind"], x["referrer"]) for x in rows[local(a).uri()]["buffers"]] == [
            (own.name, "own", None), (lib.name, "adopted", local(a / "x.py").uri())]
        assert [(r["root"], r["favorite"]) for r in data["records"]] == [(local(a).uri(), True)]
        assert data["records_file"] is None
        shown = str(view(api).buffer.text)
        assert "Current Workspace per Client" in shown and "adopted from" in shown and "★" in shown
        assert "Kept in memory only" in shown


@async_test
async def test_favorites_persist_and_another_process_shows_after_reload(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    state = tmp_path / "state"
    async with core(setup, state_dir=state) as (api, _):
        assert await api.commands.run(workspace_favorite_toggle.with_args(root=local(a).uri())) is True
        data = await api.commands.run(workspaces_show, view=view(api), unattended=True)
        assert data["records_file"] == str(state / "workspaces.json") and "restart" in data["note"]
    async with core(setup, state_dir=state, attach=False) as (api, _):
        record = api.workspaces.records()[local(a)]
        assert record.favorite
        assert await api.commands.run(workspace_favorite_toggle.with_args(root=local(a).uri())) is False
        assert local(a) not in api.workspaces.records()
