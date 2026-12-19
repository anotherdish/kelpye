"""Definition and its kin from their LSP methods, each only if offered;
LocationLinks are their selection range; locations outside the root are
kept, other URIs dropped."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeLocation,
    Declaration,
    Definition,
    Implementation,
    References,
    TypeDefinition,
)
from tests.unit.fakes.lsp import (
    TEXT_SYNC,
    FakeLanguageServer,
    LspHost,
    answering,
    ask,
    at,
    lsp_range,
    lsp_setup,
    opened,
    provided,
    uri,
)
from tests.unit.interfaces.harness import async_test, core

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "é🙂 call\n".encode(), "/ws/b.tl": b"def\n",
        "/lib": None, "/lib/x.tl": b"x\n"}
CAPS = {"textDocumentSync": TEXT_SYNC, "definitionProvider": True, "referencesProvider": True}


def script(server: FakeLanguageServer) -> None:
    server.on("textDocument/definition", [
        {"targetUri": uri("/ws/b.tl"), "targetRange": lsp_range(0, 0, 1, 0),
         "targetSelectionRange": lsp_range(0, 0, 0, 3)},
        {"targetUri": "https://example.com/x", "targetRange": lsp_range(0, 0, 0, 1),
         "targetSelectionRange": lsp_range(0, 0, 0, 1)}])

    def references(params: Any) -> Any:
        assert params["context"] == {"includeDeclaration": False}
        assert params["position"] == {"line": 0, "character": 3}  # UTF-16: é 1, 🙂 2
        return [{"uri": uri("/ws/a.tl"), "range": lsp_range(0, 4, 0, 8)},
                {"uri": uri("/lib/x.tl"), "range": lsp_range(0, 0, 0, 1)}]

    server.on("textDocument/references", references)


@async_test
async def test_definition_link_and_references() -> None:
    host = LspHost(TREE, script, encodings=("utf-16",), capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Definition, a)
        assert await ask(api, Definition(buffer=a, position=Position(0, 3))) == (
            CodeLocation(at("/ws/b.tl"), Range(Position(0, 0), Position(0, 3))),)
        assert await ask(api, References(buffer=a, position=Position(0, 2), include_declaration=False)) == (
            CodeLocation(at("/ws/a.tl"), Range(Position(0, 3), Position(0, 7))),
            CodeLocation(at("/lib/x.tl"), Range(Position(0, 0), Position(0, 1))),  # outside the root: kept
        )


@async_test
async def test_only_offered_methods_are_answered() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        [ref] = [await provided(api, Definition, a)]
        assert ref.requests == frozenset({Definition, References})
        for kind in (Declaration, TypeDefinition, Implementation):
            assert answering(api, kind, a) == []


@async_test
async def test_empty_result_is_no_answer() -> None:
    host = LspHost(TREE, lambda s: s.on("textDocument/definition", None), capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Definition, a)
        assert await ask(api, Definition(buffer=a, position=Position(0, 0))) is None


@async_test
async def test_conversion_is_a_span_counting_what_was_dropped() -> None:
    host = LspHost(TREE, script, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Definition, a)
        api.profile.start()
        await ask(api, Definition(buffer=a, position=Position(0, 0)))
        spans = [dict(r.attrs) for root in api.profile.turns(limit=10**9) for r in api.profile.tree(root.id)
                 if r.name == "lsp.convert"]
        assert spans == [{"family": "navigation", "items": 2, "kept": 1, "dropped": 1}]
