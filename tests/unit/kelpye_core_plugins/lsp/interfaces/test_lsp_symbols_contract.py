"""Symbols from ``textDocument/documentSymbol``; WorkspaceSymbols from
``workspace/symbol``, only those under ``within``."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.lang.interfaces.requests import Symbol, SymbolKind, Symbols, WorkspaceSymbols
from tests.unit.fakes.lsp import (
    ROOT,
    TEXT_SYNC,
    FakeLanguageServer,
    LspHost,
    ask,
    at,
    lsp_range,
    lsp_setup,
    opened,
    provided,
    uri,
)
from tests.unit.interfaces.harness import async_test, core

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/sub": None, "/ws/a.tl": "🙂 fn f\n".encode(),
        "/ws/sub/b.tl": b"g\n", "/lib": None, "/lib/x.tl": b"x\n"}
CAPS = {"textDocumentSync": TEXT_SYNC, "documentSymbolProvider": True, "workspaceSymbolProvider": True}


def script(server: FakeLanguageServer) -> None:
    server.on("textDocument/documentSymbol", [
        {"name": "f", "kind": 12, "range": lsp_range(0, 0, 0, 7), "selectionRange": lsp_range(0, 6, 0, 7)}])

    def symbols(params: Any) -> Any:
        assert params["query"] == "g"
        return [{"name": "g", "kind": 12, "location": {"uri": uri("/ws/sub/b.tl"), "range": lsp_range(0, 0, 0, 1)}},
                {"name": "x", "kind": 12, "location": {"uri": uri("/lib/x.tl"), "range": lsp_range(0, 0, 0, 1)}}]

    server.on("workspace/symbol", symbols)


@async_test
async def test_document_symbols_in_code_points() -> None:
    host = LspHost(TREE, script, encodings=("utf-8",), capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Symbols, a)
        assert await ask(api, Symbols(buffer=a)) == (Symbol(
            name="f", kind=SymbolKind.FUNCTION, range=Range(Position(0, 0), Position(0, 4)),
            name_range=Range(Position(0, 3), Position(0, 4))),)


@async_test
async def test_workspace_symbols_within() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        await opened(api, host)
        await provided(api, WorkspaceSymbols, ROOT)
        found = await ask(api, WorkspaceSymbols(query="g", within=ROOT), at=ROOT)
        assert [(s.name, s.at.location) for s in found] == [("g", at("/ws/sub/b.tl"))]
        sub = at("/ws/sub")
        assert [s.name for s in await ask(api, WorkspaceSymbols(query="g", within=sub), at=sub)] == ["g"]
