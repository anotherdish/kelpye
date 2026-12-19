"""``Hover`` from ``textDocument/hover``."""

from __future__ import annotations

from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler
from kelpye_core_plugins.lang.interfaces.requests import Hover, HoverDoc
from kelpye_core_plugins.lsp.implementations.features.base import HOVER, Family, Run
from kelpye_core_plugins.lsp.interfaces import convert


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client

    async def hover(request: Hover) -> HoverDoc | None:
        snap = run.snapshot(request)
        if snap is None or (at := snap.positions(client.encoding, request.position)) is None:
            return None
        result = await client.request(HOVER, lsp.HoverParams(snap.document, at[0]), flush=request.buffer)
        with run.converting(FAMILY.name, int(result is not None)) as kept:
            out = convert.hover(result, snap.text, client.encoding)
            kept(int(out is not None))
        return out

    return [run.answering(Hover, (lsp.TEXT_DOCUMENT_HOVER,), hover)]


FAMILY = Family("hover", build)
