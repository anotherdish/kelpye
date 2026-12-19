"""``Format`` from ``textDocument/formatting``, or, for a range,
``textDocument/rangeFormatting`` (None when the server can't format a
range). No edits is an answer: nothing to change."""

from __future__ import annotations

from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.text.text import TextEdit
from kelpye_core_plugins.lang.interfaces.requests import Format
from kelpye_core_plugins.lsp.implementations.features.base import FORMATTING, RANGE_FORMATTING, Family, Run
from kelpye_core_plugins.lsp.interfaces import convert


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client

    async def format(request: Format) -> tuple[TextEdit, ...] | None:
        options = lsp.FormattingOptions(tab_size=request.options.tab_size,
                                        insert_spaces=request.options.insert_spaces)
        if request.range is not None and not run.supports(lsp.TEXT_DOCUMENT_RANGE_FORMATTING, request):
            return None
        if request.range is None and not run.supports(lsp.TEXT_DOCUMENT_FORMATTING, request):
            return None
        snap = run.snapshot(request)
        if snap is None:
            return None
        if request.range is not None:
            span = snap.positions(client.encoding, request.range.start, request.range.end)
            if span is None:
                return None
            result = await client.request(RANGE_FORMATTING, lsp.DocumentRangeFormattingParams(
                snap.document, lsp.Range(*span), options), flush=request.buffer)
        else:
            result = await client.request(FORMATTING, lsp.DocumentFormattingParams(snap.document, options),
                                          flush=request.buffer)
        if not result:
            return ()
        with run.converting(FAMILY.name, len(result)) as kept:
            out = convert.text_edits(result, snap.text, client.encoding)
            kept(len(out) if out is not None else 0)
        return out

    return [run.answering(Format, (lsp.TEXT_DOCUMENT_FORMATTING, lsp.TEXT_DOCUMENT_RANGE_FORMATTING), format)]


FAMILY = Family("format", build)
