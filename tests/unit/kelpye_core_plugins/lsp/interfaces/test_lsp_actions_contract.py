"""Code actions: offered from ``textDocument/codeAction`` with only this
run's diagnostics as context; run by applying the edit (confined to the
root) and only then sending the command, to the offering server, whose
``workspace/applyEdit``s during it apply without asking; resolved first
when they carry neither; refused by another run."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kelpye.interfaces.runtime.provider import ProviderGone
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeActionKind,
    CodeActions,
    Diagnostic,
    Diagnostics,
    RunCodeAction,
    Severity,
)
from kelpye_core_plugins.lsp.interfaces.client import Clients
from tests.unit.fakes.lsp import (
    TEXT_SYNC,
    FakeLanguageServer,
    LspHost,
    answering,
    ask,
    lsp_range,
    lsp_setup,
    opened,
    provided,
    uri,
)
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"abc\n", "/x.tl": b"x\n"}
CAPS = {"textDocumentSync": TEXT_SYNC, "codeActionProvider": {"resolveProvider": True},
        "executeCommandProvider": {"commands": ["do"]}}
EVERYTHING = Range(Position(0, 0), Position(0, 3))


def text_edit(path: str, text: str, version: int | None = None) -> dict[str, Any]:
    return {"documentChanges": [{"textDocument": {"uri": uri(path), "version": version},
                                 "edits": [{"range": lsp_range(0, 0, 0, 0), "newText": text}]}]}


def script(server: FakeLanguageServer) -> None:
    def actions(params: Any) -> Any:
        return [
            {"title": "edit", "kind": "quickfix", "edit": text_edit("/ws/a.tl", "E")},
            {"title": "outside", "edit": text_edit("/x.tl", "X"), "command": {"title": "c", "command": "do"}},
            {"title": "lazy", "kind": "refactor", "data": 1},
            {"title": "cmd", "command": "do", "arguments": ["arg"]},
        ]

    async def execute(params: Any) -> Any:
        assert params["command"] == "do"
        result = await server.request("workspace/applyEdit", {"edit": text_edit("/ws/a.tl", "C")})
        assert result["applied"]
        return None

    server.on("textDocument/codeAction", actions)
    server.on("codeAction/resolve", lambda a: {**a, "edit": text_edit("/ws/a.tl", "R")})
    server.on("workspace/executeCommand", execute)


async def offered(api: Any, a: Any, **kwargs: Any) -> dict[str, CodeAction]:
    await provided(api, CodeActions, a)
    found = await ask(api, CodeActions(buffer=a, range=EVERYTHING, **kwargs))
    return {x.title: x for x in found}


async def run(api: Any, a: Any, action: CodeAction) -> Any:
    [ref] = answering(api, CodeActions, a)
    return await asyncio.wait_for(api.ask_one(ref, RunCodeAction(action=action, view=None)), 5)


@async_test
async def test_offered_with_kinds() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        actions = await offered(api, a, only=frozenset({CodeActionKind.QUICKFIX}))
        assert list(actions) == ["edit", "outside", "lazy", "cmd"]
        assert actions["edit"].kind == CodeActionKind.QUICKFIX
        [sent] = server.messages("textDocument/codeAction")
        assert sent["params"]["context"]["only"] == ["quickfix"]


@async_test
async def test_run_applies_edit_then_command_with_its_edits() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        actions = await offered(api, a)
        report = await run(api, a, actions["edit"])
        assert report.outcome is EditOutcome.APPLIED and str(a.text) == "Eabc\n"
        report = await run(api, a, actions["cmd"])  # its server edit applied without asking
        assert report.outcome is EditOutcome.APPLIED and len(report.done) == 1 and str(a.text) == "CEabc\n"
        [sent] = server.messages("workspace/executeCommand")
        assert sent["params"]["arguments"] == ["arg"]
        report = await run(api, a, actions["lazy"])  # neither edit nor command: resolved first
        assert report.outcome is EditOutcome.APPLIED and str(a.text) == "RCEabc\n"
        assert len(server.messages("codeAction/resolve")) == 1


@pytest.mark.security
@async_test
async def test_edit_not_applied_means_no_command() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        actions = await offered(api, a)
        report = await run(api, a, actions["outside"])
        assert report.outcome is EditOutcome.REFUSED
        assert server.messages("workspace/executeCommand") == []


@pytest.mark.security
@async_test
async def test_only_own_diagnostics_sent_back() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        mine = {"range": lsp_range(0, 0, 0, 1), "message": "mine", "data": {"fix": 1}}
        server.notify("textDocument/publishDiagnostics", {"uri": uri("/ws/a.tl"), "diagnostics": [mine]})
        await provided(api, Diagnostics, a)
        report = await ask(api, Diagnostics(buffer=a))
        foreign = Diagnostic(range=EVERYTHING, severity=Severity.ERROR, message="foreign", data={"x": 1})
        await offered(api, a, diagnostics=(*report.items, foreign))
        [sent] = server.messages("textDocument/codeAction")
        assert [d["message"] for d in sent["params"]["context"]["diagnostics"]] == ["mine"]
        assert sent["params"]["context"]["diagnostics"][0]["data"] == {"fix": 1}


@async_test
async def test_another_run_refuses_an_action() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        actions = await offered(api, a)
        [old] = answering(api, CodeActions, a)
        clients = api.service(Clients)
        [c] = clients.for_buffer(a)
        await clients.restart(c.key)
        await until(lambda: answering(api, CodeActions, a) not in ([], [old]))
        with pytest.raises(ProviderGone):
            await api.ask_one(old, RunCodeAction(action=actions["edit"], view=None))
        [new] = answering(api, CodeActions, a)
        assert await api.ask_one(new, RunCodeAction(action=actions["edit"], view=None)) is None  # refused
        assert str(a.text) == "abc\n"
