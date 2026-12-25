"""The Current Workspace (``ClientContext.workspace``): set from Hello.cwd,
filled by the first file focused while there is none, otherwise moved only
by ``set_workspace``; and ``Workspaces.working_root``, which defaults to it."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

from kelpye.interfaces.core_settings import HOSTS
from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import CurrentReason, WorkingRootReason, Workspace, WorkspaceReasonKind
from kelpye.interfaces.runtime.events import CurrentWorkspaceChanged, PromptChanged
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from kelpye.interfaces.ui.visit import Visit
from kelpye_core_plugins import EditingPlugin
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.harness import HELLO, Driver, async_test, clients_core, core, file, logged
from tests.unit.interfaces.ui.ui_helpers import client, until


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def project(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / ".git").mkdir(parents=True)
    (root / "src").mkdir()
    return root


def changes(api: UserApi) -> list[tuple[Workspace, Workspace | None, CurrentReason]]:
    return [(r.event.workspace, r.event.previous, r.event.reason) for r in logged(api, CurrentWorkspaceChanged)]


async def show(api: UserApi, location: Location, **kw: Any) -> None:
    client(api).view.show(await api.buffers.open(location, **kw))


# --- the Current Workspace --------------------------------------------------------------------


@async_test
async def test_it_starts_as_the_workspace_hello_cwd_lies_in(tmp_path: Path) -> None:
    root = project(tmp_path, "a")
    async with core(hello=replace(HELLO, cwd=str(root / "src"))) as (api, _):
        ws = Workspace(local(root))
        assert client(api).workspace == ws
        assert changes(api) == [(ws, None, CurrentReason.INITIAL)]


@async_test
async def test_without_one_the_first_file_focused_in_a_workspace_fills_it_untrusted_and_unasked(
        tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(hello=replace(HELLO, cwd=str(tmp_path))) as (api, _):
        assert client(api).workspace is None
        await show(api, file(tmp_path, "loose.txt"))  # in no Workspace: nothing to fill with
        assert client(api).workspace is None
        await show(api, file(a, "src/x.py"))
        ws = Workspace(local(a))
        assert client(api).workspace == ws and not api.workspaces.is_trusted(ws)
        await show(api, file(b, "y.py"))  # filled once: never moved by what is shown
        assert client(api).workspace == ws
        assert changes(api) == [(ws, None, CurrentReason.FILLED)]
        assert logged(api, PromptChanged) == []


@async_test
async def test_find_file_navigation_visits_and_a_terminals_cd_never_move_it(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(lambda api: api.enable(EditingPlugin), hello=replace(HELLO, cwd=str(a))) as (api, _):
        ws = client(api).workspace
        assert ws == Workspace(local(a))
        await api.commands.run("file-open", path=str(file(b, "f.py").path))
        source = client(api).view.buffer
        await show(api, file(b, "g.py"), context=source)  # what g d and xref do
        await clients_core(api).visit(Visit(PROTOCOL_VERSION, str(b), ("h.py",)))
        await until(lambda: client(api).view.buffer.name == "h.py")
        owner = api.child("t-terminal")
        with owner.acting():
            term = api.buffers.create("t-term", directory=local(a))
            client(api).view.show(term)
            api.buffers.set_directory(term, local(b))  # a terminal following its shell
        assert client(api).workspace == ws
        assert changes(api) == [(ws, None, CurrentReason.INITIAL)]


@async_test
async def test_setting_it_publishes_the_change_from_its_actor(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(hello=replace(HELLO, cwd=str(a))) as (api, _):
        chosen = await api.workspaces.open(local(b))
        owner = api.child("t-chooser")
        with owner.acting():
            client(api).set_workspace(chosen)
        client(api).set_workspace(chosen)  # no change: nothing published
        [*_, last] = logged(api, CurrentWorkspaceChanged)
        assert client(api).workspace == chosen
        assert (last.event.workspace, last.event.previous, last.event.reason) == (
            chosen, Workspace(local(a)), CurrentReason.CHOSEN)
        assert last.event.client == client(api).client_id and last.source.endswith("t-chooser")
        assert len(changes(api)) == 2


@async_test
async def test_each_client_has_its_own(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(hello=replace(HELLO, cwd=str(a))) as (api, _):
        first = client(api)
        second = Driver(await clients_core(api).attach(replace(HELLO, cwd=str(b))))
        try:
            [other] = [c for c in api.clients() if c.client_id != first.client_id]
            assert (first.workspace, other.workspace) == (Workspace(local(a)), Workspace(local(b)))
            other.set_workspace(Workspace(local(a)))
            first.set_workspace(Workspace(local(b)))
            assert (first.workspace, other.workspace) == (Workspace(local(b)), Workspace(local(a)))
        finally:
            await second.close()


@async_test
async def test_find_file_adopts_the_current_workspace_for_a_loose_file(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    async with core(lambda api: api.enable(EditingPlugin), hello=replace(HELLO, cwd=str(a))) as (api, _):
        await api.commands.run("file-open", path=str(file(tmp_path, "loose/x.py").path))
        w = client(api).view.buffer.workspace_binding
        assert w is not None
        assert (w.workspace, w.kind, w.via, w.referrer) == (
            Workspace(local(a)), WorkspaceReasonKind.ADOPTED, local(a), None)


# --- working_root ------------------------------------------------------------------------------


class _Remote(FakeHost):
    @property
    def id(self) -> HostId:
        return HostId("t-remote")


def remote(api: UserApi) -> None:
    class Factory:
        async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
            return _Remote({"/": None})

    api.provide_hosts("t-fake", Factory())
    api.values.set(HOSTS, {"t-remote": {"type": "t-fake"}})


@async_test
async def test_working_root_is_the_clients_current_else_home(tmp_path: Path) -> None:
    a = project(tmp_path, "a")
    async with core(remote, hello=replace(HELLO, cwd=str(a))) as (api, _):
        ws = api.workspaces
        home = local(Path((await api.host(LOCAL)).home))
        assert await ws.working_root(client(api)) == (local(a), WorkingRootReason.CURRENT)
        assert await ws.working_root(client(api), LOCAL) == (local(a), WorkingRootReason.CURRENT)
        assert await ws.working_root(client(api), HostId("t-remote")) == (
            Location.parse("t-remote:/home/u"), WorkingRootReason.HOME)
        async with core() as (bare, _):
            assert await bare.workspaces.working_root(client(bare)) == (home, WorkingRootReason.HOME)


@async_test
async def test_working_root_of_a_buffer_is_its_effective_workspaces_on_that_host(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(remote, hello=replace(HELLO, cwd=str(a))) as (api, _):
        root = api.workspaces.working_root
        assert await root(client(api), buffer=await api.buffers.open(file(b, "x.py"))) == (
            local(b), WorkingRootReason.EFFECTIVE)
        assert await root(client(api), buffer=api.buffers.create("t-loose")) == (local(a), WorkingRootReason.CURRENT)
        unseen = project(tmp_path, "c")  # a terminal's shell went somewhere never looked at
        term = api.buffers.create("t-term", directory=local(unseen / "src"))
        assert await root(client(api), buffer=term) == (local(unseen), WorkingRootReason.EFFECTIVE)
        assert await root(client(api), HostId("t-remote"), buffer=term) == (
            Location.parse("t-remote:/home/u"), WorkingRootReason.HOME)


@async_test
async def test_working_root_without_a_client_is_the_most_recently_active_clients(tmp_path: Path) -> None:
    a, b = project(tmp_path, "a"), project(tmp_path, "b")
    async with core(hello=replace(HELLO, cwd=str(a))) as (api, _):
        assert await api.workspaces.working_root(None) == (local(a), WorkingRootReason.RECENT_CLIENT)
        second = Driver(await clients_core(api).attach(replace(HELLO, cwd=str(b))))
        try:
            await second.press("C-g")  # its input makes it the most recently active
            assert await api.workspaces.working_root(None) == (local(b), WorkingRootReason.RECENT_CLIENT)
        finally:
            await second.close()
    async with core(attach=False) as (api, _):
        home = local(Path((await api.host(LOCAL)).home))
        assert await api.workspaces.working_root(None) == (home, WorkingRootReason.HOME)
