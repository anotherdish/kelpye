"""``LanguageClient`` (lsp/interfaces/client.py): one running server, as
seen by its fake (``tests/unit/fakes/lsp.py``) on a remote FakeHost.
What the server sends is untrusted: logged sanitized and bounded, shown
labelled ``lsp:<server>``.
"""

from __future__ import annotations

import asyncio
import contextvars
import time
import unicodedata
from typing import Any

import pytest
from lsprotocol import types as lsp
from lsprotocol.types import (
    Hover,
    HoverParams,
    HoverResponse,
    MarkupContent,
    ShutdownResponse,
    TextDocumentIdentifier,
)
from lsprotocol.types import Position as LspPosition

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, TextEdit
from kelpye.interfaces.ui.notification import Ack, Level, Notification, NotificationAcknowledged, Notified
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport
from kelpye_core_plugins.lsp.interfaces import (
    LABEL_PREFIX,
    MAX_LOG_BYTES,
    SETTINGS,
    TRACE,
    ServerSpec,
    Trace,
)
from kelpye_core_plugins.lsp.interfaces.client import (
    EXIT_SECONDS,
    SENT_VERSIONS,
    SHUTDOWN_SECONDS,
    Clients,
    ClientState,
    Expected,
    LanguageClient,
    Method,
)
from kelpye_core_plugins.lsp.interfaces.jsonrpc import RpcError
from tests.unit.fakes.lsp import ROOT, SERVER, FakeLanguageServer, FakeRpcError, LspHost, lsp_setup, opened, uri
from tests.unit.interfaces.harness import async_test, core, logged, view
from tests.unit.interfaces.ui.ui_helpers import client, until

HOVER: Method[HoverParams, Hover | None] = Method("textDocument/hover", HoverResponse)
CUSTOM: Method[None, None] = Method("custom/thing", ShutdownResponse)
LABEL = f"{LABEL_PREFIX}{SERVER}"
SPEC_SETTINGS = {"fake": {"a": 1, "sub": {"b": 2}}}
SPEC = ServerSpec(("fake-ls",), (".git",), env={"PATH": "/usr/bin"}, settings=SPEC_SETTINGS,
                  init_options={"opt": True})


def hover_at(line: int = 0, character: int = 0) -> HoverParams:
    return HoverParams(text_document=TextDocumentIdentifier(uri=uri("/ws/a.tl")),
                       position=LspPosition(line=line, character=character))


def the_client(api: UserApi, b: Buffer) -> LanguageClient:
    [c] = api.service(Clients).for_buffer(b)
    return c


def log_text(api: UserApi, c: LanguageClient) -> str:
    log = api.buffers.named(c.status.log)
    assert log is not None, "no log Buffer"
    return str(log.text)


def notes(api: UserApi) -> list[Notification]:
    return [n for n in api.notifications.history() if n.label == LABEL]


# --- initialize -----------------------------------------------------------------------------------


@async_test
async def test_initialize_offers_utf32_utf8_utf16_and_adopts_choice() -> None:
    host = LspHost(encodings=("utf-8",))
    async with core(lsp_setup(host, SPEC), attach=False) as (api, _):
        b, server = await opened(api, host)
        params = server.initialize_params
        assert params["capabilities"]["general"]["positionEncodings"] == ["utf-32", "utf-8", "utf-16"]
        assert params["rootUri"] == uri("/ws")
        assert params["workspaceFolders"] == [{"uri": uri("/ws"), "name": "ws"}]
        assert params["initializationOptions"] == {"opt": True}
        assert params["clientInfo"]["name"] == "kelpye"
        assert server.received[0]["method"] == "initialize"
        assert server.received[1]["method"] == "initialized"  # before any document
        c = the_client(api, b)
        assert c.encoding is PositionEncoding.UTF8
        assert c.status.state is ClientState.RUNNING and c.status.pid == server.pid
        assert c.status.command == ("/usr/bin/fake-ls",)
        assert c.capabilities is not None and c.capabilities.hover_provider


@async_test
async def test_missing_choice_means_utf16() -> None:
    host = LspHost(encodings=None)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        assert the_client(api, b).encoding is PositionEncoding.UTF16


@async_test
async def test_processId_none_on_remote_host() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        assert "processId" in server.initialize_params and server.initialize_params["processId"] is None


@async_test
async def test_client_capabilities() -> None:
    """What is offered is what the features answer: dynamic registration
    only for honoured methods, no pull diagnostics."""
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        caps = server.initialize_params["capabilities"]
        workspace, text = caps["workspace"], caps["textDocument"]
        assert workspace["applyEdit"] is True
        assert workspace["workspaceEdit"]["documentChanges"] is True
        assert sorted(workspace["workspaceEdit"]["resourceOperations"]) == ["create", "delete", "rename"]
        assert workspace["workspaceEdit"]["failureHandling"] == "abort"
        assert workspace["symbol"]["dynamicRegistration"] is True
        assert workspace["executeCommand"]["dynamicRegistration"] is True
        assert workspace["didChangeConfiguration"]["dynamicRegistration"] is False
        for feature in ("hover", "definition", "declaration", "typeDefinition", "implementation", "references",
                        "documentSymbol", "rename", "codeAction", "formatting", "rangeFormatting", "completion"):
            assert text[feature]["dynamicRegistration"] is True, feature
        assert text["synchronization"]["dynamicRegistration"] is False
        assert "diagnostic" not in text
        assert text["publishDiagnostics"]["versionSupport"] is True
        assert text["completion"]["completionItem"]["snippetSupport"] is False
        assert text["rename"]["prepareSupport"] is True
        assert text["codeAction"]["dataSupport"] is True


@async_test
async def test_handlers_registered_before_initialize() -> None:
    """A server may ask before ``initialized``; the client answers."""
    asked: list[Any] = []

    async def early(server: FakeLanguageServer, params: Any) -> Any:
        asked.append(await server.request("workspace/configuration", {"items": [{"section": "fake"}]}))
        return {"capabilities": {"textDocumentSync": 2}}

    host = LspHost(script=lambda s: s.on("initialize", lambda p: early(s, p)))
    async with core(lsp_setup(host, SPEC), attach=False) as (api, _):
        await opened(api, host)
        assert asked == [[{"a": 1, "sub": {"b": 2}}]]


@async_test
async def test_initialize_accepts_notebook_sync_selector_without_notebook() -> None:
    """A notebookSelector item may give only ``cells`` (ruff does)."""

    async def init(_: Any) -> Any:
        return {"capabilities": {"textDocumentSync": 2, "notebookDocumentSync": {
            "notebookSelector": [{"cells": [{"language": "python"}]}], "save": False}}}

    host = LspHost(script=lambda s: s.on("initialize", init))
    async with core(lsp_setup(host, SPEC), attach=False) as (api, _):
        b, _ = await opened(api, host)
        assert the_client(api, b).status.state is ClientState.RUNNING


# --- the log --------------------------------------------------------------------------------------


@async_test
async def test_stderr_always_logged() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        server.write_stderr(b"boom: something broke\n")
        await until(lambda: "boom: something broke" in log_text(api, c))


@pytest.mark.parametrize("trace", list(Trace))
@async_test
async def test_traffic_logged_only_with_trace_messages(trace: Trace) -> None:
    host = LspHost(script=lambda s: s.on("textDocument/hover", None))
    async with core(lsp_setup(host, extra=lambda api: api.values.set(TRACE, trace)), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        await c.request(HOVER, hover_at(), flush=None)
        server.write_stderr(b"stderr line\n")
        await until(lambda: "stderr line" in log_text(api, c))
        assert ("textDocument/hover" in log_text(api, c)) is (trace is Trace.MESSAGES)


@pytest.mark.security
@async_test
async def test_log_bounded_and_sanitized() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        server.write_stderr(b"\x1b[31mred\x1b[0m \x07bell \xff\xfe bad \xe2\x80\xaeevil\xc2\x9b \x00nul\n")
        await until(lambda: "nul" in log_text(api, c))
        text = log_text(api, c)
        assert "red" in text and "bell" in text and "evil" in text
        assert not [ch for ch in text if ch not in "\n\t" and unicodedata.category(ch) in ("Cc", "Cf", "Cs")]
        line = b"0123456789" * 10 + b"\n"
        for i in range(3 * MAX_LOG_BYTES // len(line)):
            server.write_stderr(line)
        server.write_stderr(b"the last line\n")
        await until(lambda: "the last line" in log_text(api, c))
        assert len(log_text(api, c).encode()) <= MAX_LOG_BYTES


@async_test
async def test_logMessage_to_log() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        server.notify("window/logMessage", {"type": 3, "message": "hello from the log"})
        server.notify("window/showMessage", {"type": 4, "message": "a log-level message"})
        await until(lambda: "a log-level message" in log_text(api, c))
        assert "hello from the log" in log_text(api, c)
        assert notes(api) == []


# --- requests -------------------------------------------------------------------------------------


@async_test
async def test_request_flushes_buffer_first() -> None:
    seen: list[str] = []

    def hover(server: FakeLanguageServer) -> None:
        server.on("textDocument/hover", lambda _: seen.append(server.text(uri("/ws/a.tl"))))

    host = LspHost(script=hover)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "typed ")])
        assert await the_client(api, b).request(HOVER, hover_at(), flush=b) is None
        assert seen == [str(b.text)]


@async_test
async def test_request_converts_result() -> None:
    host = LspHost(script=lambda s: s.on(
        "textDocument/hover", {"contents": {"kind": "markdown", "value": "**doc**"}}))
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        result = await the_client(api, b).request(HOVER, hover_at(0, 1), flush=None)
        assert isinstance(result, Hover) and isinstance(result.contents, MarkupContent)
        assert result.contents.value == "**doc**"
        [asked] = server.messages("textDocument/hover")
        assert asked["params"] == {"textDocument": {"uri": uri("/ws/a.tl")}, "position": {"line": 0, "character": 1}}


@async_test
async def test_span_per_request_with_method_label() -> None:
    def script(server: FakeLanguageServer) -> None:
        server.on("textDocument/hover", None)
        server.on("custom/thing", None)

    host = LspHost(script=script)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        c = the_client(api, b)
        api.profile.start()
        await c.request(HOVER, hover_at(), flush=None)
        await c.request(CUSTOM, None, flush=None)
        records = sorted((r for root in api.profile.turns(limit=10**6) for r in api.profile.tree(root.id)),
                         key=lambda r: r.start_ns)  # turns come slowest first
        spans = [dict(r.attrs) for r in records if r.name == "lsp.request"]
        assert [s.get("method") for s in spans] == ["textDocument.hover", "other"]
        assert not any("/ws" in str(v) or "file:" in str(v) for s in spans for v in s.values())


@pytest.mark.security
@async_test
async def test_malformed_result_raises_rpc_error_not_crash() -> None:
    answers = iter([{"contents": 42}, {"range": "nope"}, {"contents": "fine"}])
    host = LspHost(script=lambda s: s.on("textDocument/hover", lambda _: next(answers)))
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        c = the_client(api, b)
        for _ in range(2):
            with pytest.raises(RpcError):
                await c.request(HOVER, hover_at(), flush=None)
        assert c.status.state is ClientState.RUNNING
        result = await c.request(HOVER, hover_at(), flush=None)
        assert isinstance(result, Hover) and result.contents == "fine"


# --- stopping -------------------------------------------------------------------------------------


@pytest.mark.parametrize("cooperative", [True, False], ids=["cooperative", "stubborn"])
@async_test
async def test_shutdown_then_exit_then_kill_after_grace(cooperative: bool) -> None:
    host = LspHost(answer_shutdown=cooperative, honour_exit=cooperative)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        started = time.monotonic()
        await asyncio.wait_for(api.service(Clients).stop(c.key), SHUTDOWN_SECONDS + EXIT_SECONDS + 2)
        took = time.monotonic() - started
        methods = [m.get("method") for m in server.received]
        assert methods.index("shutdown") < methods.index("exit")
        assert server.killed is not cooperative
        if cooperative:
            assert took < SHUTDOWN_SECONDS
        else:
            assert took >= SHUTDOWN_SECONDS + EXIT_SECONDS - 0.1
        [status] = api.service(Clients).all()
        assert status.state is ClientState.STOPPED and status.pid is None
        assert api.service(Clients).for_buffer(b) == []


# --- what the server asks -------------------------------------------------------------------------


def with_settings(api: UserApi) -> None:
    api.in_scope(ROOT).values.set(SETTINGS, {SERVER: {"fake": {"a": 9, "sub": {"c": 3}}}})


MERGED = {"fake": {"a": 9, "sub": {"b": 2, "c": 3}}}


@pytest.mark.parametrize(("method", "params", "expected"), [
    ("workspace/configuration",
     {"items": [{"section": "fake"}, {"section": "fake.sub"}, {"section": "fake.sub.b"}, {},
                {"section": "missing"}, {"scopeUri": uri("/ws/a.tl"), "section": "fake.a"}]},
     [MERGED["fake"], MERGED["fake"]["sub"], 2, MERGED, None, 9]),
    ("workspace/workspaceFolders", None, [{"uri": uri("/ws"), "name": "ws"}]),
    ("client/registerCapability",
     {"registrations": [{"id": "1", "method": "workspace/didChangeWatchedFiles", "registerOptions": {}}]}, None),
    ("client/unregisterCapability", {"unregisterations": [{"id": "1", "method": "x"}]}, None),
    ("window/workDoneProgress/create", {"token": "t"}, None),
], ids=["configuration", "workspaceFolders", "register", "unregister", "progress-create"])
@async_test
async def test_server_request_handlers(method: str, params: Any, expected: Any) -> None:
    host = LspHost()
    async with core(lsp_setup(host, SPEC, extra=with_settings), attach=False) as (api, _):
        _, server = await opened(api, host)
        assert await asyncio.wait_for(server.request(method, params), 2) == expected


@pytest.mark.parametrize("answer", ["B", None], ids=["choose", "cancel"])
@async_test
async def test_server_request_handlers_show_message_request(answer: str | None) -> None:
    host = LspHost()
    async with core(lsp_setup(host)) as (api, d):
        assert d is not None
        b, server = await opened(api, host)
        view(api).show(b)
        ask = asyncio.ensure_future(server.request("window/showMessageRequest", {
            "type": 3, "message": "Reload the project?", "actions": [{"title": "A"}, {"title": "B"}]}))
        prompt = client(api).prompt
        await until(lambda: prompt.active is not None)
        active = prompt.active
        assert active is not None and active.owner_label == LABEL and "Reload the project?" in active.label
        if answer is None:
            await d.press("C-g")
        else:
            prompt.select([c.label for c in active.candidates].index(answer))
            await d.press("RET")
        result = await asyncio.wait_for(ask, 2)
        assert result == (None if answer is None else {"title": answer})


@async_test
async def test_show_message_request_without_a_client_showing_answers_null() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        result = await asyncio.wait_for(server.request(
            "window/showMessageRequest", {"type": 3, "message": "?", "actions": [{"title": "A"}]}), 2)
        assert result is None


@pytest.mark.security
@pytest.mark.parametrize(("kind", "level"), [(1, Level.ERROR), (2, Level.WARNING), (3, Level.INFO)])
@async_test
async def test_showMessage_notifies_labelled(kind: int, level: Level) -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        server.notify("window/showMessage", {"type": kind, "message": "it \x1b[2Jbroke\u202e"})
        await until(lambda: bool(notes(api)))
        [n] = notes(api)
        assert n.level is level and n.origin == LABEL and "broke" in n.text
        assert "\x1b" not in n.text and "\u202e" not in n.text


@async_test
async def test_progress_shown_after_1s_throttled_acknowledged_on_end() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        assert await server.request("window/workDoneProgress/create", {"token": "quick"}) is None
        server.notify("$/progress", {"token": "quick", "value": {"kind": "begin", "title": "Quick"}})
        await asyncio.sleep(0.3)
        server.notify("$/progress", {"token": "quick", "value": {"kind": "end"}})

        assert await server.request("window/workDoneProgress/create", {"token": "t1"}) is None
        server.notify("$/progress", {"token": "t1", "value": {"kind": "begin", "title": "Indexing"}})
        await asyncio.sleep(0.6)
        assert notes(api) == []  # Quick ended early, Indexing hasn't lasted a second
        await until(lambda: bool(notes(api)), timeout=2)
        [n] = notes(api)
        assert "Indexing" in n.text and n.ack is Ack.MANUAL and n.key == "progress:t1"
        for pct in range(0, 100, 5):
            server.notify("$/progress", {"token": "t1", "value": {"kind": "report", "percentage": pct}})
            await asyncio.sleep(0.025)
        await asyncio.sleep(0.1)
        shown = [r for r in logged(api, Notified) if r.event.notification.label == LABEL]
        assert len(shown) <= 3  # begin, then at most one update a second
        server.notify("$/progress", {"token": "t1", "value": {"kind": "end", "message": "done"}})
        await until(lambda: any(r.event.notification.key == "progress:t1"
                                for r in logged(api, NotificationAcknowledged)))
        assert all("Quick" not in n.text for n in notes(api))


@async_test
async def test_didChangeConfiguration_on_setting_change() -> None:
    host = LspHost()
    async with core(lsp_setup(host, SPEC), attach=False) as (api, _):
        _, server = await opened(api, host)
        assert server.messages("workspace/didChangeConfiguration") == []
        with_settings(api)
        await server.wait_for("workspace/didChangeConfiguration")
        assert await server.request("workspace/configuration", {"items": [{"section": "fake"}]}) == [MERGED["fake"]]


# --- what was sent --------------------------------------------------------------------------------


@async_test
async def test_sent_versions() -> None:
    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        c = the_client(api, b)
        first = c.sent(b)
        assert first is not None and first.version == b.version and str(first.text) == "a\n"
        texts = {b.version: str(b.text)}
        for i in range(SENT_VERSIONS + 1):
            b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), str(i))])
            await server.until(lambda: server.text(uri("/ws/a.tl")) == str(b.text))  # each change flushed
            texts[b.version] = str(b.text)
        sent = c.sent(b)
        assert sent is not None and sent.version == b.version and str(sent.text) == str(b.text)
        kept = {v: str(t) for v in texts if (t := sent.text_at(v)) is not None}
        assert kept == dict(list(texts.items())[-SENT_VERSIONS:])
        await api.service(Clients).stop(c.key)
        assert c.sent(b) is None  # not open with a run


# --- run-scoped registrations ---------------------------------------------------------------------


@async_test
async def test_feature_handlers_end_with_run() -> None:
    seen: list[str] = []
    runs: list[LanguageClient] = []

    async def answer(_: None) -> None:
        seen.append("request")

    def feature(c: LanguageClient, _registrar: Any) -> None:
        runs.append(c)
        if len(runs) == 1:  # only the first run registers
            c.on_notification("custom/note", type(None), lambda _: seen.append("note"))
            c.on_request("custom/ask", type(None), answer)

    host = LspHost()
    async with core(lsp_setup(host, SPEC), attach=False) as (api, _):
        b, server = await opened(api, host)
        clients = api.service(Clients)
        clients.add_feature(feature)
        assert await asyncio.wait_for(server.request("custom/ask"), 2) is None
        server.notify("custom/note")
        await until(lambda: seen == ["request", "note"])
        await clients.restart(the_client(api, b).key)
        await until(lambda: len(runs) == 2 and bool(clients.for_buffer(b)))
        new = host.server
        with pytest.raises(FakeRpcError):
            await asyncio.wait_for(new.request("custom/ask"), 2)
        assert await asyncio.wait_for(new.request("workspace/configuration", {"items": [{"section": "fake.a"}]}),
                                      2) == [1]  # the client's own handlers stay
        new.notify("custom/note")
        await asyncio.sleep(0.05)
        assert seen == ["request", "note"]


# --- workspace/applyEdit --------------------------------------------------------------------------

EDIT = {"label": "fix", "edit": {"changes": {uri("/ws/a.tl"): [
    {"range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}}, "newText": "x"}]}}}
MARK: contextvars.ContextVar[str] = contextvars.ContextVar("MARK", default="none")


@async_test
async def test_apply_edit_runs_in_expecting_context() -> None:
    calls: list[tuple[str, Expected | None, str]] = []

    async def apply(params: lsp.ApplyWorkspaceEditParams, expected: Expected | None) -> EditReport:
        calls.append((params.label or "", expected, MARK.get()))
        if expected is None:
            return EditReport(outcome=EditOutcome.REFUSED, reason="nobody asked")
        return EditReport(outcome=EditOutcome.APPLIED)

    host = LspHost()
    async with core(lsp_setup(host)) as (api, _):
        b, server = await opened(api, host)
        api.service(Clients).add_feature(lambda c, _r: c.on_apply_edit(apply))
        c = the_client(api, b)
        v = view(api)
        token = MARK.set("command")
        try:
            with c.expecting_edits(v) as reports:
                MARK.set("after-entry")  # the context is the one the command opened it in
                result = await asyncio.wait_for(server.request("workspace/applyEdit", EDIT), 2)
        finally:
            MARK.reset(token)
        assert result == {"applied": True}
        assert calls == [("fix", Expected(v), "command")]
        assert [r.outcome for r in reports] == [EditOutcome.APPLIED]
        result = await asyncio.wait_for(server.request("workspace/applyEdit", EDIT), 2)
        assert result["applied"] is False and result["failureReason"] == "nobody asked"
        assert calls[-1] == ("fix", None, "none")


@async_test
async def test_apply_edit_finishes_when_the_run_ends() -> None:
    """Ending the request never leaves an edit half-applied."""
    started, gate = asyncio.Event(), asyncio.Event()

    async def apply(_params: lsp.ApplyWorkspaceEditParams, _expected: Expected | None) -> EditReport:
        started.set()
        await gate.wait()
        return EditReport(outcome=EditOutcome.APPLIED)

    host = LspHost()
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        api.service(Clients).add_feature(lambda c, _r: c.on_apply_edit(apply))
        c = the_client(api, b)
        with c.expecting_edits(None) as reports:
            asking = asyncio.ensure_future(server.request("workspace/applyEdit", EDIT))
            await asyncio.wait_for(started.wait(), 2)
            await api.service(Clients).stop(c.key)
            gate.set()
            await until(lambda: bool(reports))
        assert [r.outcome for r in reports] == [EditOutcome.APPLIED]
        asking.cancel()
