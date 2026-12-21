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

from kelpye.interfaces.hosts import host as host_api
from kelpye.interfaces.hosts.workspace import TrustChoice, TrustSource, Workspace
from kelpye.interfaces.runtime.events import CommandInvoked, Event, EventRecord, HostConnected, HostDisconnected
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, ActivePrompt, PromptCancelled
from kelpye_core_plugins.lang.interfaces.requests import Format
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import (
    IDLE_SECONDS,
    LABEL_PREFIX,
    LANGUAGE_SERVERS,
    LSP_STOP,
    ServerSpec,
)
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    ClientState,
    ClientStateChanged,
    LanguageClient,
    NotStarted,
    NotStartedReason,
)
from kelpye_core_plugins.lsp.interfaces.policy import RestartPolicy
from tests.unit.fakes.hosts import Link
from tests.unit.fakes.lsp import (
    LANG,
    PROGRAM,
    ROOT,
    SERVER,
    LspHost,
    at,
    lsp_setup,
    opened,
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
        api.at(other).values.set(LANGUAGE_SERVERS, (SERVER,))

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

        await api.commands.run(LSP_STOP, view=view(api))
        await until(lambda: logged(api, ClientStateChanged)[-1].event.status.state is ClientState.STOPPED)
        stopping = logged(api, ClientStateChanged)[2:]
        assert [r.event.status.state for r in stopping] == [ClientState.STOPPING, ClientState.STOPPED]
        for r in stopping:
            assert any(isinstance(e, CommandInvoked) and e.command == LSP_STOP for e in chain(api, r))


@async_test
async def test_feature_hook_registrar_closed_on_stop() -> None:
    host = LspHost(TREE)
    calls: list[tuple[ClientKey, Registrar]] = []

    async def formatted(req: Format) -> None:
        return None

    def feature(c: LanguageClient, at: Registrar) -> None:
        calls.append((c.key, at))
        at.add_provider("fake-format", Format.answered_by(formatted))

    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        sub = clients(api).add_feature(feature)  # added while one runs: called for it now
        assert len(calls) == 1 and calls[0][1].scope.key == ROOT.uri()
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

    def feature(c: LanguageClient, at: Registrar) -> None:
        at.add_provider("fake-format", Format.answered_by(formatted))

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

