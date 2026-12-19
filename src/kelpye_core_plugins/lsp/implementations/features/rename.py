"""``Rename`` from ``textDocument/rename``; ``PrepareRename`` from
``textDocument/prepareRename``, only when the server offers it
(``prepareProvider``)."""

from __future__ import annotations

from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.text.text import Range, Text
from kelpye_core_plugins.lang.interfaces.edits import WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import PrepareRename, Rename, RenameTarget
from kelpye_core_plugins.lsp.implementations.features.base import PREPARE_RENAME, RENAME, Family, Run
from kelpye_core_plugins.lsp.interfaces import convert
from kelpye_core_plugins.lsp.interfaces.convert import LABEL


def _text_of(text: Text, r: Range) -> str:
    if r.start.line != r.end.line:
        return ""
    return text.line(r.start.line)[r.start.col:r.end.col]


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client
    options = client.options(lsp.TEXT_DOCUMENT_RENAME)
    prepares = isinstance(options, lsp.RenameOptions) and bool(options.prepare_provider)

    async def prepare(request: PrepareRename) -> RenameTarget | None:
        snap = run.snapshot(request)
        if snap is None or (at := snap.positions(client.encoding, request.position)) is None:
            return None
        result = await client.request(PREPARE_RENAME, lsp.PrepareRenameParams(snap.document, at[0]),
                                      flush=request.buffer)
        if isinstance(result, lsp.PrepareRenamePlaceholder):
            span, placeholder = result.range, result.placeholder
        elif isinstance(result, lsp.Range):
            span, placeholder = result, None
        else:  # null, or defaultBehavior: the client would guess, and lang does that itself
            return None
        try:
            [r] = convert.ranges(snap.text, client.encoding, [span])
        except ValueError:
            return None
        name = (placeholder if placeholder is not None else _text_of(snap.text, r))[:LABEL]
        return RenameTarget(r, name) if name else None

    async def rename(request: Rename) -> WorkspaceEdit | None:
        snap = run.snapshot(request)
        if snap is None or (at := snap.positions(client.encoding, request.position)) is None:
            return None
        result = await client.request(RENAME, lsp.RenameParams(snap.document, at[0], request.new_name),
                                      flush=request.buffer)
        if result is None:
            return None
        with run.converting(FAMILY.name, 1) as kept:
            out = convert.workspace_edit(result, run.host, client.encoding)
            kept(int(out is not None))
        return out

    return [run.answering(PrepareRename, (lsp.TEXT_DOCUMENT_RENAME,), prepare) if prepares else None,
            run.answering(Rename, (lsp.TEXT_DOCUMENT_RENAME,), rename)]


FAMILY = Family("rename", build)
