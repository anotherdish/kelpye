"""Completions from ``textDocument/completion``: a typed character the
server doesn't list asks nothing; the trigger is sent as its context;
an incomplete list says so; resolving fills details without moving the
edit, and only when the server resolves."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.lang.interfaces.requests import (
    Completions,
    Doc,
    ResolveCompletion,
    Trigger,
    TriggerKind,
)
from tests.unit.fakes.lsp import TEXT_SYNC, LspHost, answering, ask, lsp_range, lsp_setup, opened, provided
from tests.unit.interfaces.harness import async_test, core

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "🙂 fo\n".encode()}
END = Position(0, 4)


def caps(resolve: bool) -> dict[str, Any]:
    return {"textDocumentSync": TEXT_SYNC,
            "completionProvider": {"triggerCharacters": ["."], "resolveProvider": resolve}}


def complete(params: Any) -> Any:
    return {"isIncomplete": True, "items": [
        {"label": "foo", "textEdit": {"range": lsp_range(0, 3, 0, 5), "newText": "foo"}, "data": 7},
        {"label": "bad", "textEdit": {"range": lsp_range(0, 0, 0, 1), "newText": "x"}},  # not at the cursor
    ]}


def resolve(item: Any) -> Any:
    assert item["data"] == 7
    return {**item, "textEdit": {"range": lsp_range(0, 0, 0, 0), "newText": "moved"},
            "documentation": "Foo docs", "detail": "() -> foo"}


def script(server: Any) -> None:
    server.on("textDocument/completion", complete)
    server.on("completionItem/resolve", resolve)


@async_test
async def test_completions_and_resolve() -> None:
    host = LspHost(TREE, script, encodings=("utf-16",), capabilities=caps(True))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        await provided(api, Completions, a)
        assert await ask(api, Completions(buffer=a, position=END, trigger=Trigger(TriggerKind.TYPED, "x"))) is None
        assert server.messages("textDocument/completion") == []
        found = await ask(api, Completions(buffer=a, position=END, trigger=Trigger(TriggerKind.TYPED, ".")))
        [sent] = server.messages("textDocument/completion")
        assert sent["params"]["context"] == {"triggerKind": 2, "triggerCharacter": "."}
        assert sent["params"]["position"] == {"line": 0, "character": 5}
        assert found.incomplete and [i.label for i in found.items] == ["foo"]
        [item] = found.items
        assert item.edit == TextEdit(Range(Position(0, 2), END), "foo")
        await ask(api, Completions(buffer=a, position=END, trigger=Trigger(TriggerKind.INCOMPLETE)))
        assert server.messages("textDocument/completion")[-1]["params"]["context"] == {"triggerKind": 3}

        [ref] = answering(api, Completions, a)
        resolved = await api.ask_one(ref, ResolveCompletion(item=item))
        assert resolved.edit == item.edit  # never moved
        assert resolved.doc == Doc("Foo docs") and resolved.detail == "() -> foo"


@async_test
async def test_no_resolve_provider_no_resolve() -> None:
    host = LspHost(TREE, script, capabilities=caps(False))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        ref = await provided(api, Completions, a)
        assert ResolveCompletion not in ref.requests
