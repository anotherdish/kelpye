"""``Completions`` from ``textDocument/completion`` and, when the server
offers it (``resolveProvider``), ``ResolveCompletion`` from
``completionItem/resolve``.

A typed character the server doesn't list in ``triggerCharacters`` gets no
answer and sends nothing. An item's ``data`` is ``_Item``: the server's
item and what it was converted against, so resolving fills in its details
without moving its edit. Commit characters aren't used.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Any

import attrs
from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler, ProviderGone
from kelpye.interfaces.text.text import Position, Text
from kelpye_core_plugins.lang.interfaces.requests import (
    CompletionItem,
    CompletionList,
    Completions,
    ResolveCompletion,
    TriggerKind,
)
from kelpye_core_plugins.lsp.implementations.features.base import COMPLETION, COMPLETION_RESOLVE, Family, Run
from kelpye_core_plugins.lsp.interfaces import convert

_KINDS = {
    TriggerKind.TYPED: lsp.CompletionTriggerKind.TriggerCharacter,
    TriggerKind.INVOKED: lsp.CompletionTriggerKind.Invoked,
    TriggerKind.INCOMPLETE: lsp.CompletionTriggerKind.TriggerForIncompleteCompletions,
}


@dataclass(frozen=True, slots=True, eq=False)
class _Item:
    run: str  # Run.id
    item: lsp.CompletionItem
    text: Text
    position: Position
    defaults: lsp.CompletionItemDefaults | None


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client
    options = client.options(lsp.TEXT_DOCUMENT_COMPLETION)
    resolves = isinstance(options, lsp.CompletionOptions) and bool(options.resolve_provider)

    async def complete(request: Completions) -> CompletionList | None:
        trigger = request.trigger
        if trigger.kind is TriggerKind.TYPED:
            here = client.options(lsp.TEXT_DOCUMENT_COMPLETION, request.buffer)
            if trigger.character not in (getattr(here, "trigger_characters", None) or ()):
                return None
        snap = run.snapshot(request)
        if snap is None or (at := snap.positions(client.encoding, request.position)) is None:
            return None
        context = lsp.CompletionContext(_KINDS[trigger.kind], trigger.character)
        result = await client.request(COMPLETION, lsp.CompletionParams(snap.document, at[0], context=context),
                                      flush=request.buffer)
        given = len(result.items if isinstance(result, lsp.CompletionList) else result or ())
        with run.converting(FAMILY.name, min(given, convert.COMPLETION_ITEMS)) as kept:
            out = convert.completion(result, snap.text, client.encoding, request.position)
            kept(len(out.items))
        defaults = result.item_defaults if isinstance(result, lsp.CompletionList) else None
        items = tuple(dataclasses.replace(i, data=_Item(run.id, i.data, snap.text, request.position, defaults))
                      for i in out.items if isinstance(i.data, lsp.CompletionItem))
        return CompletionList(items, out.incomplete) if items or out.incomplete else None

    async def resolve(request: ResolveCompletion) -> CompletionItem | None:
        held = request.item.data
        if not isinstance(held, _Item) or held.run != run.id:
            raise ProviderGone(run.server)
        got = await client.request(COMPLETION_RESOLVE, held.item, flush=None)
        merged = attrs.evolve(held.item, documentation=got.documentation or held.item.documentation,
                              detail=got.detail or held.item.detail,
                              additional_text_edits=got.additional_text_edits or held.item.additional_text_edits)
        item = convert.completion_item(merged, held.text, client.encoding, held.position, held.defaults)
        if item is None:
            return None
        return dataclasses.replace(request.item, detail=item.detail, doc=item.doc, extra_edits=item.extra_edits,
                                   data=_Item(run.id, merged, held.text, held.position, held.defaults))

    return [run.answering(Completions, (lsp.TEXT_DOCUMENT_COMPLETION,), complete),
            run.answering(ResolveCompletion, (lsp.TEXT_DOCUMENT_COMPLETION,), resolve) if resolves else None]


FAMILY = Family("completion", build)
