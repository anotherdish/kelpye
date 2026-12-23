"""The Workspace pickers (findandpick/implementations/pickers/workspaces.py):
known Workspaces first, then a scan beneath ``workspace.search_roots``; the
favorites alone; their actions run the core's Workspace Commands as chosen
runs, so an Agent Session driving them is checked."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.commands import workspace_favorite_toggle, workspace_list, workspace_select, workspace_trust
from kelpye.interfaces.core_settings import (
    AGENT_PERMISSIONS,
    WORKSPACE_MARKERS,
    WORKSPACE_SEARCH_DEPTH,
    WORKSPACE_SEARCH_ROOTS,
)
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied, PermissionKey
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins import FavoriteWorkspacesPicker, WorkspacesPicker
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, FindOptions, Picker
from tests import own_init
from tests.unit.interfaces.harness import async_test, cmd, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def project(root: Path, *markers: str) -> Path:
    for m in markers or (".git",):
        (root / m).mkdir(parents=True, exist_ok=True)
    return root


@asynccontextmanager
async def ready(tmp_path: Path, depth: int = 3, *,
                denied: tuple[PermissionKey, ...] = (), allowed: tuple[PermissionKey, ...] = ()
                ) -> AsyncIterator[tuple[UserApi, FindContext]]:
    def setup(api: UserApi) -> None:
        own_init.activate(api)
        api.values.update(AGENT_PERMISSIONS, {**dict.fromkeys(denied, "deny"), **dict.fromkeys(allowed, "allow")})
        api.values.set(WORKSPACE_MARKERS, (".git", "pyproject.toml"))
        api.values.set(WORKSPACE_SEARCH_ROOTS, (str(tmp_path / "src"),))
        api.values.set(WORKSPACE_SEARCH_DEPTH, depth)

    (tmp_path / "src").mkdir(exist_ok=True)
    async with core(setup) as (api, _):
        ctx = FindContext(api, view(api), await api.host(LOCAL), PurePosixPath(tmp_path), FindOptions(),
                          workspace=client(api).workspace)
        yield api, ctx


async def found(picker: Picker[Any], ctx: FindContext) -> list[Entry[Any]]:
    return [e async for e in picker.find("", ctx)]


def make[P: Picker[Any]](cls: type[P]) -> P:
    return cls(cls.Config())


@async_test
async def test_the_scan_stops_at_workspaces_skips_hidden_and_respects_depth(tmp_path: Path) -> None:
    src = tmp_path / "src"
    a = project(src / "a")
    project(src / "a" / "nested")  # inside a found Workspace: not descended into
    b = project(src / "group" / "b", "pyproject.toml")
    project(src / ".hidden" / "c")
    project(src / "node_modules" / "d")
    project(src / "x" / "y" / "z" / "deep")  # depth 4
    async with ready(tmp_path) as (api, ctx):
        roots = [e.value for e in await found(make(WorkspacesPicker), ctx)]
        assert roots == [local(a), local(b)]
        assert [w.root for w in api.workspaces.all()] == []  # found, not opened
    async with ready(tmp_path, depth=1) as (_, ctx):
        assert [e.value for e in await found(make(WorkspacesPicker), ctx)] == [local(a)]


@async_test
async def test_closing_the_finder_stops_the_scan(tmp_path: Path) -> None:
    src = tmp_path / "src"
    for i in range(5):
        project(src / f"p{i}")
    async with ready(tmp_path) as (_, ctx):
        stream = make(WorkspacesPicker).find("", ctx)
        first = await anext(stream)
        await stream.aclose()
        assert first.value == local(src / "p0")


@async_test
async def test_known_ones_come_first_with_their_state(tmp_path: Path) -> None:
    src = tmp_path / "src"
    scanned = project(src / "scanned")
    fav, trusted = project(tmp_path / "fav"), project(tmp_path / "trusted")
    async with ready(tmp_path) as (api, ctx):
        await api.workspaces.set_favorite(local(fav), True)
        await api.workspaces.trust(local(trusted), TrustSource.COMMAND)
        await api.workspaces.visited(local(trusted))
        entries = await found(make(WorkspacesPicker), ctx)
        assert [e.value for e in entries] == [local(fav), local(trusted), local(scanned)]
        details = [e.detail for e in entries]
        assert details[0] == "★ " and details[1] == "trusted · just now" and details[2] == ""
        favorites = await found(make(FavoriteWorkspacesPicker), ctx)
        assert [e.value for e in favorites] == [local(fav)]


@async_test
async def test_the_favorite_toggle_persists(tmp_path: Path) -> None:
    a = project(tmp_path / "src" / "a")
    async with ready(tmp_path) as (api, ctx):
        picker = make(WorkspacesPicker)
        [entry] = await found(picker, ctx)
        assert await picker.act("favorite", [entry], ctx) is True  # keeps the picker open
        record = api.workspaces.records()[local(a)]
        assert record.favorite
        assert [e.value for e in await found(make(FavoriteWorkspacesPicker), ctx)] == [local(a)]
        await picker.act("favorite", [entry], ctx)
        assert local(a) not in api.workspaces.records()


@pytest.mark.security
@async_test
async def test_trust_actions_run_the_commands_so_an_agent_is_checked(tmp_path: Path) -> None:
    """The actions run inside the picker's own run (here ``t-pick``, allowed),
    where only a chosen run is checked again."""
    a = project(tmp_path / "src" / "a")
    async with ready(tmp_path, denied=(workspace_trust, workspace_select), allowed=(cmd("t-pick"),)) as (api, ctx):
        picker = make(WorkspacesPicker)
        [entry] = await found(picker, ctx)

        @command("t-pick")
        async def t_pick(action: str) -> bool:
            return await picker.act(action, [entry], ctx)

        api.register_command(t_pick)
        s = api.child("t-session", label="Agent", agent_session=True)
        with s.acting():
            with pytest.raises(PermissionDenied):
                await api.commands.run("t-pick", action="trust")
            with pytest.raises(PermissionDenied):
                await api.commands.run("t-pick", action="select")
            assert await api.commands.run("t-pick", action="favorite")  # allowed by the starter
        assert api.workspaces.trust_of(local(a)) is None
        assert api.workspaces.records()[local(a)].favorite
        await api.commands.run("t-pick", action="trust")  # the user
        assert api.workspaces.trust_of(local(a)) is not None
        await api.commands.run("t-pick", action="untrust")
        assert api.workspaces.trust_of(local(a)) is None
        assert api.agent_permissions.decide(workspace_favorite_toggle.name).policy == "allow"


@async_test
async def test_picking_one_makes_it_current_and_opens_its_files(tmp_path: Path) -> None:
    a = project(tmp_path / "src" / "a")
    (a / "main.py").write_text("x\n")
    async with ready(tmp_path) as (api, ctx):
        await api.workspaces.trust(local(a), TrustSource.COMMAND)  # so nothing asks about trust
        picker = make(WorkspacesPicker)
        [entry] = await found(picker, ctx)
        run = asyncio.ensure_future(picker.act("default", [entry], ctx))
        prompt = client(api).prompt
        await until(lambda: prompt.active is not None)
        assert client(api).workspace == Workspace(local(a))
        assert prompt.active is not None and prompt.active.label == "files: "
        await until(lambda: prompt.active is not None and any(c.label == "main.py" for c in prompt.active.candidates))
        prompt.cancel()
        assert await asyncio.wait_for(run, 5) is False
        record = api.workspaces.records()[local(a)]
        assert record.last_visited is not None


@pytest.mark.parametrize("keys", ["M-s", "ESC s"])
@async_test
async def test_the_select_key_makes_it_current_and_closes_the_picker(tmp_path: Path, keys: str) -> None:
    a = project(tmp_path / "src" / "a")

    def setup(api: UserApi) -> None:
        own_init.activate(api)
        api.values.set(WORKSPACE_MARKERS, (".git",))
        api.values.set(WORKSPACE_SEARCH_ROOTS, (str(tmp_path / "src"),))

    async with core(setup) as (api, d):
        assert d is not None
        await api.workspaces.trust(local(a), TrustSource.COMMAND)  # so nothing asks about trust
        before, prompt = view(api).buffer, client(api).prompt
        run = asyncio.ensure_future(api.commands.run(workspace_list, view=view(api)))
        await until(lambda: prompt.active is not None and len(prompt.active.candidates) > 0)
        await d.press(keys)
        await asyncio.wait_for(run, 5)
        assert client(api).workspace == Workspace(local(a))
        assert prompt.active is None and view(api).buffer is before  # no file picker
