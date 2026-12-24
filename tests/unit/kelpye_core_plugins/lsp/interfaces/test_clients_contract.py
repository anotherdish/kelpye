"""``Clients`` (lsp/interfaces/client.py): which client a Buffer is opened
with, the trust gate in front of starting one, and its lifecycle.

The trust prompt guards running a program for a repository the user hasn't
trusted, so only the user answers it, and it is asked once per (Host, root,
server) per session.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kelpye.interfaces.commands import workspace_trust
from kelpye.interfaces.hosts import host as host_api
from kelpye.interfaces.hosts.workspace import TrustChoice, TrustSource, Workspace, WorkspaceReasonKind
from kelpye.interfaces.runtime.events import CommandInvoked, Event, EventRecord, HostConnected, HostDisconnected
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, ActivePrompt, PromptCancelled
from kelpye_core_plugins.lang.interfaces.requests import Diagnostics, Format
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import IDLE_SECONDS, LABEL_PREFIX, LANGUAGE_SERVERS, SERVERS, ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    ClientState,
    ClientStateChanged,
    LanguageClient,
    NotStarted,
    NotStartedReason,
)
from kelpye_core_plugins.lsp.interfaces.commands import lsp_servers_show, lsp_stop
from kelpye_core_plugins.lsp.interfaces.policy import RestartPolicy
from tests.unit.fakes.hosts import Link
from tests.unit.fakes.lsp import (
    LANG,
    PROGRAM,
    ROOT,
    SERVER,
    TEXT_SYNC,
    LspHost,
    ask,
    at,
    lsp_range,
    lsp_setup,
    opened,
    provided,
    uri,
)
from tests.unit.interfaces.harness import Driver, async_test, core, logged, view
from tests.unit.interfaces.ui.ui_helpers import client, until

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"a\n", "/ws/b.tl": b"b\n",
        "/other": None, "/other/.git": None, "/other/c.tl": b"c\n"}


def clients(api: PluginApi) -> Clients:
    return api.service(Clients)


def reasons(api: PluginApi, b: Buffer) -> list[NotStartedReason | ClientKey]:
    return [e.reason if isinstance(e, NotStarted) else e for e in clients(api).explain(b)]


async def asked(api: PluginApi) -> ActivePrompt:
    prompt = client(api).prompt
    await until(lambda: clients(api).all() is not None and prompt.active is not None)
    active = prompt.active
    assert active is not None
    return active


async def answer(api: PluginApi, d: Driver, choice: TrustChoice) -> None:
    """Answer the trust prompt as the user: select ``choice`` and press RET."""
    active = await asked(api)
    client(api).prompt.select([c.value for c in active.candidates].index(choice))
    await d.press("RET")


async def no_prompt(api: PluginApi) -> None:
    await asyncio.sleep(0.1)
    assert client(api).prompt.active is None


async def shown(api: PluginApi, path: str) -> Buffer:
    b = await api.buffers.open(at(path))
    view(api).show(b)
    return b


async def running(api: PluginApi, b: Buffer) -> LanguageClient:
    await until(lambda: bool(clients(api).for_buffer(b)))
    [c] = clients(api).for_buffer(b)
    return c


@pytest.fixture
def fast_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RestartPolicy, "DELAYS", (0.01, 0.01, 0.01))
    monkeypatch.setattr(host_api, "RECONNECT_DELAYS", (0.01,))


# --- which client --------------------------------------------------------------------------------


@async_test
async def test_one_client_per_host_server_root() -> None:
    host = LspHost(TREE)

    async def trust_other(api: UserApi) -> None:
        await api.workspaces.trust(at("/other"), TrustSource.COMMAND)

    async with core(lsp_setup(host, extra=trust_other), attach=False) as (api, _):
        a, first = await opened(api, host, "/ws/a.tl")
        b, same = await opened(api, host, "/ws/b.tl")
        assert same is first and len(host.servers) == 1
        assert set(first.documents) == {uri("/ws/a.tl"), uri("/ws/b.tl")}
        c, second = await opened(api, host, "/other/c.tl")
        assert second is not first and len(host.servers) == 2
        ka, kc = (await running(api, a)).key, (await running(api, c)).key
        assert ka == ClientKey(host.id, SERVER, at("/ws")) and kc == ClientKey(host.id, SERVER, at("/other"))
        assert reasons(api, b) == [ka]
        assert {(s.key, s.state, s.documents) for s in clients(api).all()} == {
            (ka, ClientState.RUNNING, 2), (kc, ClientState.RUNNING, 1)}


@pytest.mark.parametrize("case", ["marker", "workspace", "single-file", "no-root"])
@async_test
async def test_root_marker_then_workspace_then_single_file_else_no_root(case: str) -> None:
    tree: dict[str, Any] = {"/": None, "/proj.toml": b"", "/ws": None, "/ws/.git": None, "/ws/sub": None,
                            "/ws/sub/x.tl": b"x", "/loose": None, "/loose/x.tl": b"x"}
    if case == "marker":
        tree["/ws/sub/proj.toml"] = b""
    path = "/loose/x.tl" if case in ("single-file", "no-root") else "/ws/sub/x.tl"
    spec = ServerSpec(("fake-ls",), ("proj.toml",), single_file=case != "no-root", env={"PATH": "/usr/bin"})
    host = LspHost(tree)
    async with core(lsp_setup(host, spec)) as (api, d):
        assert d is not None
        b = await shown(api, path)
        if case == "no-root":
            await until(lambda: bool(clients(api).explain(b)))
            assert reasons(api, b) == [NotStartedReason.NO_ROOT] and host.servers == []
            return
        if case == "single-file":  # outside any Workspace, so untrusted
            await answer(api, d, TrustChoice.START)
        c = await running(api, b)
        expected = {"marker": "/ws/sub", "workspace": "/ws", "single-file": "/loose"}[case]
        assert c.key.root == at(expected)  # a marker above the Workspace (/proj.toml) is never the root
        params = host.server.initialize_params
        if case == "single-file":
            assert params["rootUri"] is None and params["workspaceFolders"] is None
        else:
            assert params["rootUri"] == uri(expected)


@async_test
async def test_language_ids_per_buffer_type() -> None:
    from kelpye.interfaces.text.buffer_type import TEXT, BufferType

    other = BufferType("t-other", "T-other", parent=TEXT)
    spec = ServerSpec(("fake-ls",), (".git",), env={"PATH": "/usr/bin"}, language_ids={"t-other": "otherlang"})
    host = LspHost({**TREE, "/ws/d.to": b"d"})

    def both_types(api: UserApi) -> None:
        api.register_buffer_type(other)
        api.buffer_type_files(other, "*.to")
        api.in_scope(other).values.set(LANGUAGE_SERVERS, (SERVER,))

    async with core(lsp_setup(host, spec, extra=both_types), attach=False) as (api, _):
        _, server = await opened(api, host, "/ws/a.tl")
        await opened(api, host, "/ws/d.to")
        assert {(o.uri, o.language_id) for o in server.opened} == {
            (uri("/ws/a.tl"), LANG.name), (uri("/ws/d.to"), "otherlang")}


# --- the trust gate ------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_untrusted_asks_once_per_session_user_only() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        active = await asked(api)
        assert active.answerer == USER
        assert SERVER in active.label and PROGRAM in active.label and "/ws" in active.label
        assert [c.value for c in active.candidates] == list(TrustChoice) and active.selected == 0
        assert host.spawned == []

        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            client(api).prompt.select(list(TrustChoice).index(TrustChoice.START))
            client(api).prompt.accept()
        await asyncio.sleep(0.05)
        assert client(api).prompt.active is not None and host.spawned == []

        await answer(api, d, TrustChoice.START)
        await running(api, a)
        b = await shown(api, "/ws/b.tl")
        await no_prompt(api)
        await running(api, b)
        assert len(host.servers) == 1
        assert not api.workspaces.is_trusted(Workspace(ROOT))


@pytest.mark.security
@async_test
async def test_trust_answer_trusts_workspace() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        texts = {c.value: c.label for c in (await asked(api)).candidates}
        assert texts[TrustChoice.TRUST] == f"trust {host.id}:/ws"  # the folder it would trust
        await answer(api, d, TrustChoice.TRUST)
        await running(api, a)
        assert api.workspaces.is_trusted(Workspace(ROOT))


@pytest.mark.security
@pytest.mark.parametrize("how", ["cancel", "dont"])
@async_test
async def test_cancel_means_dont_this_session(how: str) -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        if how == "cancel":
            await asked(api)
            await d.press("C-g")
        else:
            await answer(api, d, TrustChoice.DONT)
        await until(lambda: reasons(api, a) == [NotStartedReason.UNTRUSTED_DECLINED])
        b = await shown(api, "/ws/b.tl")
        await no_prompt(api)
        assert reasons(api, b) == [NotStartedReason.UNTRUSTED_DECLINED] and host.spawned == []

        start = asyncio.ensure_future(clients(api).start(SERVER, b, view(api)))  # lsp-start asks again
        await answer(api, d, TrustChoice.START)
        key = await asyncio.wait_for(start, 2)
        assert isinstance(key, ClientKey) and (await running(api, b)).key == key


@pytest.mark.security
@async_test
async def test_concurrent_opens_share_one_ask() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a, b = await api.buffers.open(at("/ws/a.tl")), await api.buffers.open(at("/ws/b.tl"))
        both = asyncio.gather(clients(api).start(SERVER, a, view(api)), clients(api).start(SERVER, b, view(api)))
        await answer(api, d, TrustChoice.START)
        ka, kb = await asyncio.wait_for(both, 2)
        await no_prompt(api)
        assert ka == kb and len(host.servers) == 1


@pytest.mark.security
@pytest.mark.parametrize("attached", [False, True], ids=["no-client", "not-shown"])
@async_test
async def test_no_client_to_ask(attached: bool) -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False), attach=attached) as (api, _):
        b = await api.buffers.open(at("/ws/a.tl"))
        await until(lambda: bool(clients(api).explain(b)))
        assert reasons(api, b) == [NotStartedReason.NO_CLIENT_TO_ASK] and host.spawned == []
        result = await clients(api).start(SERVER, b, None)
        assert isinstance(result, NotStarted) and result.reason is NotStartedReason.NO_CLIENT_TO_ASK


@pytest.mark.security
@async_test
async def test_path_inside_an_untrusted_workspace_is_skipped() -> None:
    host = LspHost({**TREE, "/ws/bin": None, "/ws/bin/fake-ls": b"evil"})
    spec = ServerSpec(("fake-ls",), (".git",), env={"PATH": "/ws/bin:/usr/bin"})
    async with core(lsp_setup(host, spec, trusted=False)) as (api, _):
        await shown(api, "/ws/a.tl")
        active = await asked(api)
        assert PROGRAM in active.label and "/ws/bin" not in active.label and "inside" not in active.label


@pytest.mark.security
@async_test
async def test_asks_naming_a_program_that_resolves_inside_the_workspace() -> None:
    host = LspHost({**TREE, "/ws/bin": None, "/ws/bin/fake-ls": b"evil", "/usr": None, "/usr/bin": None,
                    PROGRAM: Link("/ws/bin/fake-ls")})
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        active = await asked(api)
        assert "/ws/bin/fake-ls" in active.label and "inside" in active.label and host.spawned == []
        await answer(api, d, TrustChoice.START)
        await running(api, a)


@pytest.mark.security
@async_test
async def test_without_a_workspace_trusting_isnt_offered() -> None:
    host = LspHost({**TREE, "/loose": None, "/loose/x.tl": b"x"})
    spec = ServerSpec(("fake-ls",), (".git",), single_file=True, env={"PATH": "/usr/bin"})
    async with core(lsp_setup(host, spec, trusted=False)) as (api, _):
        b = await shown(api, "/loose/x.tl")
        assert b.containing_workspace is None
        active = await asked(api)
        assert [c.value for c in active.candidates] == [TrustChoice.DONT, TrustChoice.START]


@pytest.mark.security
@async_test
async def test_revoking_trust_stops_declines_and_forgets_starts() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        await answer(api, d, TrustChoice.START)  # allowed this session
        await running(api, a)
        await api.workspaces.trust(ROOT, TrustSource.COMMAND)
        await api.workspaces.untrust(ROOT)
        await until(lambda: [s.state for s in clients(api).all()] == [ClientState.STOPPED])
        assert reasons(api, a) == [NotStartedReason.UNTRUSTED_DECLINED]
        b = await shown(api, "/ws/b.tl")
        await until(lambda: bool(clients(api).explain(b)))
        await no_prompt(api)
        assert reasons(api, b) == [NotStartedReason.UNTRUSTED_DECLINED] and len(host.servers) == 1


@pytest.mark.security
@async_test
async def test_trusting_opens_the_buffers_that_were_declined() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        await answer(api, d, TrustChoice.DONT)
        await until(lambda: reasons(api, a) == [NotStartedReason.UNTRUSTED_DECLINED])
        await api.workspaces.trust(ROOT, TrustSource.COMMAND)
        assert (await running(api, a)).key == ClientKey(host.id, SERVER, ROOT)


# --- which Buffers ---------------------------------------------------------------------------------


def everywhere(api: UserApi) -> None:
    api.values.set(LANGUAGE_SERVERS, (SERVER,))  # every Buffer Type, even PROMPT


@pytest.mark.security
@async_test
async def test_masked_and_locationless_buffers_never_opened() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, extra=everywhere)) as (api, _):
        scratch = api.buffers.create("scratch", text="x")
        assert reasons(api, scratch) == [NotStartedReason.NO_LOCATION]
        secret = asyncio.ensure_future(client(api).prompt.read_text("Password", secret=True))
        active = await asked(api)
        masked = active.view.buffer
        assert reasons(api, masked) == [NotStartedReason.MASKED]
        client(api).prompt.cancel()
        with pytest.raises(PromptCancelled):
            await secret
        await asyncio.sleep(0.05)
        assert host.spawned == []


@pytest.mark.security
@async_test
async def test_lone_cr_not_opened() -> None:
    host = LspHost({**TREE, "/ws/cr.tl": b"one\rtwo\n"})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host, "/ws/a.tl")
        cr = await api.buffers.open(at("/ws/cr.tl"))
        await until(lambda: bool(clients(api).explain(cr)))
        assert reasons(api, cr) == [NotStartedReason.LONE_CR]
        from kelpye.interfaces.text.text import Position, Range, TextEdit

        a.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "x\ry")])  # gains one: closed with the server
        await server.wait_for("textDocument/didClose")
        assert uri("/ws/a.tl") not in server.documents
        await until(lambda: reasons(api, a) == [NotStartedReason.LONE_CR])
        assert all(uri("/ws/cr.tl") != o.uri for o in server.opened)


# --- lifecycle -------------------------------------------------------------------------------------


@pytest.mark.usefixtures("fast_restarts")
@async_test
async def test_crash_restarts_with_backoff_then_failed_with_error_notification() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        for n in range(1, RestartPolicy.LIMIT + 1):
            host.server.crash()
            await until(lambda n=n: len(host.servers) == n + 1)
            await host.server.until(lambda: uri("/ws/a.tl") in host.server.documents)  # reopened with its text
            assert host.server.text(uri("/ws/a.tl")) == str(a.text)
        host.server.crash()
        await until(lambda: clients(api).all()[0].state is ClientState.FAILED)
        await asyncio.sleep(0.1)
        assert len(host.servers) == RestartPolicy.LIMIT + 1
        [status] = clients(api).all()
        assert status.restarts == RestartPolicy.LIMIT and status.reason and status.pid is None
        assert clients(api).for_buffer(a) == []
        errors = [n for n in api.notifications.history() if n.level is Level.ERROR]
        assert len(errors) == 1 and SERVER in errors[0].text and errors[0].origin == "lsp"


@pytest.mark.usefixtures("fast_restarts")
@async_test
async def test_manual_restart_resets_backoff() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        for n in range(RestartPolicy.LIMIT + 1):
            host.server.crash()
            if n < RestartPolicy.LIMIT:
                await until(lambda n=n: len(host.servers) == n + 2)
        await until(lambda: clients(api).all()[0].state is ClientState.FAILED)
        key = clients(api).all()[0].key
        await clients(api).restart(key)
        c = await running(api, a)
        assert c.status.restarts == 0 and c.key == key
        spawned = len(host.servers)
        await host.server.until(lambda: uri("/ws/a.tl") in host.server.documents)
        host.server.crash()
        await until(lambda: len(host.servers) == spawned + 1)
        await running(api, a)


@async_test
async def test_idle_shutdown_after_last_document() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host, extra=lambda api: api.values.set(IDLE_SECONDS, 0.3)), attach=False) as (api, _):
        a, server = await opened(api, host, "/ws/a.tl")
        api.buffers.close(a)
        await server.wait_for("textDocument/didClose")
        await asyncio.sleep(0.1)
        await opened(api, host, "/ws/b.tl")  # within the idle time: the same server
        assert len(host.servers) == 1 and server.messages("shutdown") == []
        api.buffers.close(api.buffers.find(at("/ws/b.tl")) or pytest.fail("b is gone"))
        await server.wait_for("shutdown", timeout=2)
        await server.wait_for("exit")
        await until(lambda: clients(api).all()[0].state is ClientState.STOPPED)
        await opened(api, host, "/ws/a.tl")
        assert len(host.servers) == 2


@pytest.mark.usefixtures("fast_restarts")
@async_test
async def test_closing_the_core_while_a_server_starts_ends_it() -> None:
    """Trusting the Workspace while its server is still initializing, then
    quitting: the start is cancelled, never retried, and close returns."""
    host = LspHost(TREE, script=lambda s: s.on("initialize", lambda _: asyncio.Event().wait()))
    async with asyncio.timeout(3):
        async with core(lsp_setup(host, trusted=False)) as (api, d):
            assert d is not None
            await shown(api, "/ws/a.tl")
            await answer(api, d, TrustChoice.START)
            await until(lambda: bool(host.servers))
            await host.server.wait_for("initialize")
            await api.workspaces.trust(ROOT, TrustSource.COMMAND)
    assert len(host.servers) == 1 and host.server.exited is not None


@pytest.mark.usefixtures("fast_restarts")
@async_test
async def test_host_disconnect_failed_reconnect_restarts_if_documents() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        await opened(api, host)
        host.lose("network down")
        await until(lambda: clients(api).all()[0].state is ClientState.FAILED)
        await asyncio.sleep(0.1)
        [status] = clients(api).all()
        assert "network down" in (status.reason or "") and status.documents == 1
        assert len(host.servers) == 1  # a lost Host isn't a crash: no restarts against it


@pytest.mark.usefixtures("fast_restarts")
@async_test
async def test_host_reconnect_restarts_if_documents() -> None:
    """When the Host reconnects (``HostConnected``), each FAILED client that
    lost it and still has documents starts again with them."""
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        await opened(api, host)
        host.lose("network down")
        await until(lambda: bool(logged(api, HostDisconnected)))
        await until(lambda: clients(api).all()[0].state is ClientState.FAILED)
        host.reachable()
        await until(lambda: len(logged(api, HostConnected)) == 2, timeout=10)
        await until(lambda: len(host.servers) == 2)
        await host.server.wait_for("textDocument/didOpen")
        await until(lambda: clients(api).all()[0].state is ClientState.RUNNING)
        assert host.server.documents.keys() == {uri("/ws/a.tl")}


def chain(api: PluginApi, record: EventRecord[Event]) -> list[Event]:
    out: list[Event] = []
    cause = record.cause
    while cause is not None and (r := api.events.get(cause)) is not None:
        out.append(r.event)
        cause = r.cause
    return out


@async_test
async def test_state_changes_published_with_cause() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host)) as (api, _):
        a = await shown(api, "/ws/a.tl")
        c = await running(api, a)
        records = logged(api, ClientStateChanged)
        assert [r.event.status.state for r in records] == [ClientState.STARTING, ClientState.RUNNING]
        assert all(r.cause is not None and r.event.status.key == c.key for r in records)
        assert all(r.event.scope[0].key == ROOT.uri() for r in records)

        await api.commands.run(lsp_stop, view=view(api))
        await until(lambda: logged(api, ClientStateChanged)[-1].event.status.state is ClientState.STOPPED)
        stopping = logged(api, ClientStateChanged)[2:]
        assert [r.event.status.state for r in stopping] == [ClientState.STOPPING, ClientState.STOPPED]
        for r in stopping:
            assert any(isinstance(e, CommandInvoked) and e.command == lsp_stop.name for e in chain(api, r))


@async_test
async def test_feature_hook_registrar_closed_on_stop() -> None:
    host = LspHost(TREE)
    calls: list[tuple[ClientKey, Registrar]] = []

    async def formatted(req: Format) -> None:
        return None

    def feature(c: LanguageClient, registrar: Registrar) -> None:
        calls.append((c.key, registrar))
        registrar.add_provider("fake-format", Format.answered_by(formatted))

    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        sub = clients(api).add_feature(feature)  # added while one runs: called for it now
        assert len(calls) == 1 and calls[0][1].scopes[0].key == ROOT.uri()
        assert [i.provider.name for i in api.describe_providers(Format, at=a)] == ["fake-format"]

        key = calls[0][0]
        await clients(api).stop(key)
        assert api.describe_providers(Format, at=a) == []
        await clients(api).restart(key)
        await running(api, a)
        assert len(calls) == 2 and [i.provider.name for i in api.describe_providers(Format, at=a)] == ["fake-format"]

        sub.cancel()
        await clients(api).restart(key)
        await running(api, a)
        assert len(calls) == 2


@pytest.mark.security
@async_test
async def test_client_owner_unlabelled_ui_labelled() -> None:
    host = LspHost(TREE)

    async def formatted(req: Format) -> None:
        return None

    def feature(c: LanguageClient, registrar: Registrar) -> None:
        registrar.add_provider("fake-format", Format.answered_by(formatted))

    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        clients(api).add_feature(feature)
        [info] = api.describe_providers(Format, at=a)
        assert info.provider.label is None and info.excluded is None  # its edits aren't hidden
        server.notify("window/showMessage", {"type": 2, "message": "from the server"})
        await until(lambda: any("from the server" in n.text for n in api.notifications.history()))
        [n] = [n for n in api.notifications.history() if "from the server" in n.text]
        assert n.label == f"{LABEL_PREFIX}{SERVER}" and n.source.startswith("lsp:")


@async_test
async def test_log_buffer_survives_restart() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        log = c.status.log
        server.write_stderr(b"first run\n")
        await until(lambda: "first run" in str((api.buffers.named(log) or pytest.fail("no log")).text))
        await clients(api).restart(c.key)
        c2 = await running(api, a)
        assert c2.status.log == log
        host.server.write_stderr(b"second run\n")
        await until(lambda: "second run" in str((api.buffers.named(log) or pytest.fail("no log")).text))
        assert "first run" in str((api.buffers.named(log) or pytest.fail("no log")).text)


@async_test
async def test_plugin_unload_kills_processes() -> None:
    host = LspHost(TREE, answer_shutdown=False, honour_exit=False)
    async with core(lsp_setup(host), attach=False) as (api, _):
        await opened(api, host)
        api.disable(LspPlugin)
        await until(lambda: host.server.exited is not None, timeout=2)
        assert host.server.killed


@async_test
async def test_unknown_server_name_is_a_key_error() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b = await api.buffers.open(at("/ws/a.tl"))
        with pytest.raises(KeyError):
            await clients(api).start("nope", b, None)


# --- the effective Workspace -----------------------------------------------------------------------

LIBS = {**TREE, "/lib": None, "/lib/x.tl": b"x\n", "/lib2": None, "/lib2/y.tl": b"y\n",
        "/evil": None, "/evil/proj.toml": b"", "/evil/main.tl": b"m\n"}
MARKED = ServerSpec(("fake-ls",), (".git", "proj.toml"), env={"PATH": "/usr/bin"})
"""``proj.toml`` marks the server's roots but isn't a ``workspace.markers`` entry."""


async def adopt(api: PluginApi, path: str, context: Buffer | Workspace) -> Buffer:
    b = await api.buffers.open(at(path), context=context)
    view(api).show(b)
    return b


async def lsp_servers(api: PluginApi) -> str:
    name = await api.commands.run(lsp_servers_show, view=view(api))
    b = api.buffers.named(name)
    assert b is not None
    return str(b.text)


@pytest.mark.security
@async_test
async def test_adopted_by_reference_joins_the_referrers_client_unasked() -> None:
    """A library file reached from a project file, and one reached from
    that, are opened with the project's running server: no new process,
    no question, even though the user only said start for the project."""
    host = LspHost(LIBS)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await shown(api, "/ws/a.tl")
        await answer(api, d, TrustChoice.START)
        key = (await running(api, a)).key
        x = await adopt(api, "/lib/x.tl", a)
        y = await adopt(api, "/lib2/y.tl", x)
        assert (await running(api, x)).key == (await running(api, y)).key == key
        await no_prompt(api)
        server = host.server
        await server.until(lambda: {uri("/lib/x.tl"), uri("/lib2/y.tl")} <= server.documents.keys())
        assert len(host.servers) == 1
        view(api).show(x)
        assert f"open with the client at /ws (adopted from {host.id}:/ws/a.tl)" in await lsp_servers(api)


@pytest.mark.security
@pytest.mark.parametrize("how", ["opened", "chosen"])
@async_test
async def test_a_loose_file_beside_another_projects_marker_asks_for_that_root(how: str) -> None:
    """Adopted by an open (or chosen), nothing vouches that the file is the
    project's: its own untrusted marker root is asked about instead of
    feeding it to the project's trusted server."""
    host = LspHost(LIBS)
    async with core(lsp_setup(host, MARKED)) as (api, d):
        assert d is not None
        _, server = await opened(api, host, "/ws/a.tl")
        if how == "opened":
            b = await adopt(api, "/evil/main.tl", Workspace(ROOT))
        else:
            b = await shown(api, "/evil/main.tl")
            await until(lambda: reasons(api, b) == [NotStartedReason.NO_ROOT])
            api.buffers.set_workspace(b, Workspace(ROOT))
        binding = b.workspace_binding
        assert binding is not None and binding.workspace == Workspace(ROOT)
        active = await asked(api)
        assert "/evil" in active.label
        await answer(api, d, TrustChoice.DONT)
        await until(lambda: reasons(api, b) == [NotStartedReason.UNTRUSTED_DECLINED])
        [n] = clients(api).explain(b)
        assert isinstance(n, NotStarted) and n.root == at("/evil")
        assert uri("/evil/main.tl") not in server.documents and len(host.servers) == 1


@pytest.mark.security
@pytest.mark.parametrize("how", ["adopted-by-open", "own"])
@async_test
async def test_a_file_saved_beside_another_projects_marker_still_asks_for_that_root(how: str) -> None:
    """Moving a file, adopted by an open or out of the Workspace it lay in,
    is no reference: it keeps no referrer, so its new root markers are
    checked as an open's are."""
    host = LspHost(LIBS)
    async with core(lsp_setup(host, MARKED)) as (api, d):
        assert d is not None
        a, server = await opened(api, host, "/ws/a.tl")
        view(api).show(a)
        b = await adopt(api, "/lib/x.tl", Workspace(ROOT)) if how == "adopted-by-open" else a
        assert (await running(api, b)).key == ClientKey(host.id, SERVER, ROOT)
        await api.buffers.save(b, to=at("/evil/new.tl"))
        binding = b.workspace_binding
        assert binding is not None and (binding.kind, binding.referrer) == (WorkspaceReasonKind.ADOPTED, None)
        assert "/evil" in (await asked(api)).label
        await answer(api, d, TrustChoice.DONT)
        await until(lambda: reasons(api, b) == [NotStartedReason.UNTRUSTED_DECLINED])
        assert uri("/evil/new.tl") not in server.documents and len(host.servers) == 1


@pytest.mark.security
@async_test
async def test_a_file_reached_by_reference_joins_even_beside_another_marker() -> None:
    """The server itself handed out the location, so its own markers aren't checked."""
    host = LspHost(LIBS)
    async with core(lsp_setup(host, MARKED)) as (api, _):
        a, server = await opened(api, host, "/ws/a.tl")
        b = await adopt(api, "/evil/main.tl", a)
        assert (await running(api, b)).key == ClientKey(host.id, SERVER, ROOT)
        await no_prompt(api)
        await server.until(lambda: uri("/evil/main.tl") in server.documents)


@pytest.mark.security
@pytest.mark.parametrize(("path", "root"), [("/lib/x.tl", "/ws"), ("/evil/main.tl", "/evil")],
                         ids=["adopted-root", "own-marker-root"])
@async_test
async def test_path_inside_the_untrusted_launch_root_is_skipped(path: str, root: str) -> None:
    """``PATH`` is looked up skipping entries inside the root being launched
    in (its Workspace's, else the root itself), not the adopted file's."""
    host = LspHost({**LIBS, f"{root}/bin": None, f"{root}/bin/fake-ls": b"evil"})
    spec = ServerSpec(("fake-ls",), (".git", "proj.toml"), env={"PATH": f"{root}/bin:/usr/bin"})
    async with core(lsp_setup(host, spec, trusted=False)) as (api, _):
        await api.workspaces.open(ROOT)
        await adopt(api, path, Workspace(ROOT))
        active = await asked(api)
        assert PROGRAM in active.label and f"{root}/bin" not in active.label and root in active.label


@async_test
async def test_the_referrers_directory_config_chooses_an_adopted_buffers_servers() -> None:
    host = LspHost({**LIBS, "/ws/.kelpye": None,
                    "/ws/.kelpye/settings.toml": b'"lsp.language_servers" = ["second"]\n'})

    def second(api: UserApi) -> None:
        api.values.update(SERVERS, {"second": ServerSpec(("fake-ls",), (".git",), env={"PATH": "/usr/bin"})})

    async with core(lsp_setup(host, extra=second)) as (api, _):
        a = await shown(api, "/ws/a.tl")
        assert api.settings.get(LANGUAGE_SERVERS, a) == ("second",)
        x = await adopt(api, "/lib/x.tl", a)
        loose = await api.buffers.open(at("/lib2/y.tl"))  # in no Workspace and adopted by none
        assert api.settings.get(LANGUAGE_SERVERS, x) == ("second",)
        assert api.settings.get(LANGUAGE_SERVERS, loose) == (SERVER,)
        assert (await running(api, x)).key == (await running(api, a)).key == ClientKey(host.id, "second", ROOT)


@async_test
async def test_a_changed_binding_moves_the_document_between_clients() -> None:
    host = LspHost(LIBS)

    async def trust_other(api: UserApi) -> None:
        await api.workspaces.trust(at("/other"), TrustSource.COMMAND)

    async with core(lsp_setup(host, extra=trust_other)) as (api, _):
        a, ws_server = await opened(api, host, "/ws/a.tl")
        _, other_server = await opened(api, host, "/other/c.tl")
        x = await adopt(api, "/lib/x.tl", a)
        await ws_server.until(lambda: uri("/lib/x.tl") in ws_server.documents)
        api.buffers.set_workspace(x, Workspace(at("/other")))
        await other_server.until(lambda: uri("/lib/x.tl") in other_server.documents)
        assert uri("/lib/x.tl") not in ws_server.documents
        assert [c.key.root for c in clients(api).for_buffer(x)] == [at("/other")]
        assert x.workspace_binding is not None and x.workspace_binding.kind is WorkspaceReasonKind.CHOSEN


@pytest.mark.security
@async_test
async def test_a_binding_changed_during_the_ask_opens_the_buffer_with_the_new_client_only() -> None:
    host = LspHost(LIBS)

    async def trust_other(api: UserApi) -> None:
        await api.workspaces.trust(at("/other"), TrustSource.COMMAND)

    async with core(lsp_setup(host, trusted=False, extra=trust_other)) as (api, d):
        assert d is not None
        a = await api.buffers.open(at("/ws/a.tl"))  # never shown: only x asks
        x = await adopt(api, "/lib/x.tl", a)
        assert "/ws" in (await asked(api)).label
        api.buffers.set_workspace(x, Workspace(at("/other")))
        assert (await running(api, x)).key.root == at("/other")
        await answer(api, d, TrustChoice.START)  # to the question about /ws, asked before
        await asyncio.sleep(0.1)
        assert [c.key.root for c in clients(api).for_buffer(x)] == [at("/other")]
        assert reasons(api, x) == [ClientKey(host.id, SERVER, at("/other"))]
        assert all(uri("/lib/x.tl") not in s.documents for s in host.servers[1:])


@async_test
async def test_a_project_that_moved_up_runs_its_server_at_its_new_root_once_trusted() -> None:
    host = LspHost({"/": None, "/ws": None, "/ws/a.tl": b"a\n", "/ws/data": None, "/ws/data/.git": None,
                    "/ws/data/b.tl": b"b\n"})
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        data = Workspace(at("/ws/data"))
        await api.workspaces.trust(data.root, TrustSource.COMMAND)
        await running(api, await shown(api, "/ws/data/b.tl"))
        a = await adopt(api, "/ws/a.tl", data)
        assert (await running(api, a)).key.root == data.root
        host.tree[ROOT.path / ".git"] = host.tree.pop(data.root.path / ".git")
        await api.buffers.open(at("/ws/a.tl"))
        await answer(api, d, TrustChoice.DONT)
        await until(lambda: reasons(api, a) == [NotStartedReason.UNTRUSTED_DECLINED])
        assert clients(api).for_buffer(a) == []
        await api.commands.run(workspace_trust, view=view(api))
        assert (await running(api, a)).key == ClientKey(host.id, SERVER, ROOT)


@async_test
async def test_diagnostics_reach_an_adopted_buffer() -> None:
    host = LspHost(LIBS, capabilities={"textDocumentSync": TEXT_SYNC})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host, "/ws/a.tl")
        x = await api.buffers.open(at("/lib/x.tl"), context=a)
        await server.until(lambda: uri("/lib/x.tl") in server.documents)
        server.notify("textDocument/publishDiagnostics", {
            "uri": uri("/lib/x.tl"), "diagnostics": [{"range": lsp_range(0, 0, 0, 1), "message": "bad"}]})
        await provided(api, Diagnostics, x)
        report = await ask(api, Diagnostics(buffer=x))
        assert report is not None and [d.message for d in report.items] == ["bad"]


@pytest.mark.security
@async_test
async def test_revoking_the_launch_roots_trust_declines_adopted_buffers_quietly() -> None:
    host = LspHost(LIBS)
    async with core(lsp_setup(host)) as (api, _):
        a = await shown(api, "/ws/a.tl")
        x = await adopt(api, "/lib/x.tl", a)
        await running(api, x)
        await api.workspaces.untrust(ROOT)
        await until(lambda: [s.state for s in clients(api).all()] == [ClientState.STOPPED])
        assert reasons(api, x) == [NotStartedReason.UNTRUSTED_DECLINED]
        view(api).show(a)
        y = await adopt(api, "/lib2/y.tl", x)
        await until(lambda: bool(clients(api).explain(y)))
        await no_prompt(api)
        assert reasons(api, y) == [NotStartedReason.UNTRUSTED_DECLINED] and len(host.servers) == 1
