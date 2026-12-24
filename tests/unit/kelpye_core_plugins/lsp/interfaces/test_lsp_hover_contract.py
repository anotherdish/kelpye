"""Hover from ``textDocument/hover``, and what every feature does: one
Provider per family named after the server at ``directory(root)``,
positions in the server's units, nothing sent for a Buffer the run hasn't
opened."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.config.scope import DirectoryScope
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.lang.interfaces.requests import Definition, Doc, Hover, HoverDoc, Markup
from tests.unit.fakes.lsp import (
    ROOT,
    SERVER,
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
)
from tests.unit.interfaces.harness import async_test, core

TEXT = "x = 'héllo🙂' + name\n"  # ``name`` is at code point 15, UTF-16 unit 16
TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": TEXT.encode(), "/ws/c.txt": b"name\n"}


def script(server: FakeLanguageServer) -> None:
    def hover(params: Any) -> Any:
        assert params["position"] == {"line": 0, "character": 16}
        return {"contents": {"kind": "markdown", "value": "**name**"}, "range": lsp_range(0, 16, 0, 20)}

    server.on("textDocument/hover", hover)


@async_test
async def test_hover_converted_in_server_units() -> None:
    host = LspHost(TREE, script, encodings=("utf-16",), capabilities={"textDocumentSync": TEXT_SYNC,
                                                                        "hoverProvider": True})
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        ref = await provided(api, Hover, b)
        assert ref.name == SERVER and ref.label is None
        scope = ref.provenance.scope
        assert scope is not None and isinstance(scope, DirectoryScope) and scope.key == ROOT.uri()
        assert await ask(api, Hover(buffer=b, position=Position(0, 15))) == HoverDoc(
            Doc("**name**", Markup.MARKDOWN), Range(Position(0, 15), Position(0, 19)))
        assert len(server.messages("textDocument/hover")) == 1


@async_test
async def test_unoffered_family_has_no_provider() -> None:
    host = LspHost(TREE, capabilities={"textDocumentSync": TEXT_SYNC, "definitionProvider": True})
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        await provided(api, Definition, b)
        assert answering(api, Hover, b) == []


@async_test
async def test_buffer_not_open_with_the_run_sends_nothing() -> None:
    host = LspHost(TREE, script, encodings=("utf-16",), capabilities={"textDocumentSync": TEXT_SYNC,
                                                                        "hoverProvider": True})
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, server = await opened(api, host)
        await provided(api, Hover, b)
        other = await api.buffers.open(at("/ws/c.txt"))  # under the root, but not a server's type
        assert answering(api, Hover, other)
        assert await ask(api, Hover(buffer=other, position=Position(0, 1))) is None
        assert server.messages("textDocument/hover") == []
