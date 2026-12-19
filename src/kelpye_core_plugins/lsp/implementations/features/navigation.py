"""Definition, Declaration, TypeDefinition, Implementation and References,
each answered only if the server offers its method. Locations outside the
root are kept: a definition may be in a library."""

from __future__ import annotations

from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeLocation,
    Declaration,
    Definition,
    Implementation,
    Navigation,
    References,
    TypeDefinition,
)
from kelpye_core_plugins.lsp.implementations.features.base import (
    DECLARATION,
    DEFINITION,
    IMPLEMENTATION,
    REFERENCES,
    TYPE_DEFINITION,
    Family,
    Located,
    Run,
)
from kelpye_core_plugins.lsp.interfaces import convert

_POINTED = (
    (Definition, DEFINITION, lsp.DefinitionParams),
    (Declaration, DECLARATION, lsp.DeclarationParams),
    (TypeDefinition, TYPE_DEFINITION, lsp.TypeDefinitionParams),
    (Implementation, IMPLEMENTATION, lsp.ImplementationParams),
)


def _count(result: Located) -> int:
    return 0 if result is None else 1 if isinstance(result, lsp.Location) else len(result)


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client

    def answer(method: Any, params: Any) -> Any:
        async def locate(request: Navigation) -> tuple[CodeLocation, ...] | None:
            snap = run.snapshot(request)
            if snap is None or (at := snap.positions(client.encoding, request.position)) is None:
                return None
            if isinstance(request, References):
                sent = lsp.ReferenceParams(context=lsp.ReferenceContext(request.include_declaration),
                                           text_document=snap.document, position=at[0])
            else:
                sent = params(snap.document, at[0])
            result = await client.request(method, sent, flush=request.buffer)
            with run.converting(FAMILY.name, _count(result)) as kept:
                out = convert.locations(result, run.host, client.encoding, run.texts(snap))
                kept(len(out))
            return out or None

        return locate

    return [
        *(run.answering(kind, (method.name,), answer(method, params)) for kind, method, params in _POINTED),
        run.answering(References, (REFERENCES.name,), answer(REFERENCES, None)),
    ]


FAMILY = Family("navigation", build)
