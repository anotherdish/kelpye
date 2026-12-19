"""``Symbols`` from ``textDocument/documentSymbol``; ``WorkspaceSymbols``
from ``workspace/symbol``, only those under ``within``."""

from __future__ import annotations

from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler
from kelpye_core_plugins.lang.interfaces.requests import Symbol, Symbols, WorkspaceSymbol, WorkspaceSymbols
from kelpye_core_plugins.lsp.implementations.features.base import DOCUMENT_SYMBOL, WORKSPACE_SYMBOL, Family, Run
from kelpye_core_plugins.lsp.interfaces import convert


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client

    async def symbols(request: Symbols) -> tuple[Symbol, ...] | None:
        snap = run.snapshot(request)
        if snap is None:
            return None
        result = await client.request(DOCUMENT_SYMBOL, lsp.DocumentSymbolParams(snap.document),
                                      flush=request.buffer)
        with run.converting(FAMILY.name, len(result or ())) as kept:
            out = convert.symbols(result, snap.text, client.encoding)
            kept(len(out))
        return out or None

    async def workspace(request: WorkspaceSymbols) -> tuple[WorkspaceSymbol, ...] | None:
        if request.within.host != run.host:
            return None
        result = await client.request(WORKSPACE_SYMBOL, lsp.WorkspaceSymbolParams(request.query), flush=None)
        with run.converting(FAMILY.name, len(result or ())) as kept:
            out = tuple(s for s in convert.workspace_symbols(result, run.host, client.encoding, run.texts())
                        if s.at.location.is_within(request.within))
            kept(len(out))
        return out or None

    return [run.answering(Symbols, (lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL,), symbols),
            run.answering(WorkspaceSymbols, (lsp.WORKSPACE_SYMBOL,), workspace)]


FAMILY = Family("symbols", build)
