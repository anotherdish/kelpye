"""Format from ``textDocument/formatting``, a range from
``textDocument/rangeFormatting`` (no answer when the server can't); the
options sent; no edits is an empty answer; overlapping edits are none."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.lang.interfaces.requests import Format, FormatOptions
from tests.unit.fakes.lsp import TEXT_SYNC, LspHost, ask, lsp_range, lsp_setup, opened, provided
from tests.unit.interfaces.harness import async_test, core

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "🙂  x\ny\n".encode()}
OPTIONS = FormatOptions(tab_size=2, insert_spaces=True)


def whole(params: Any) -> Any:
    assert params["options"] == {"tabSize": 2, "insertSpaces": True}
    return [{"range": lsp_range(0, 2, 0, 4), "newText": " "}]  # UTF-16 units


@async_test
async def test_format_whole_buffer() -> None:
    host = LspHost(TREE, lambda s: s.on("textDocument/formatting", whole), encodings=("utf-16",),
                   capabilities={"textDocumentSync": TEXT_SYNC, "documentFormattingProvider": True})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        await provided(api, Format, a)
        assert await ask(api, Format(buffer=a, options=OPTIONS)) == (TextEdit(Range(Position(0, 1), Position(0, 3)), " "),)
        server.on("textDocument/formatting", [])
        assert await ask(api, Format(buffer=a, options=OPTIONS)) == ()
        server.on("textDocument/formatting", [{"range": lsp_range(0, 0, 0, 3), "newText": "a"},
                                              {"range": lsp_range(0, 2, 0, 4), "newText": "b"}])
        assert await ask(api, Format(buffer=a, options=OPTIONS)) is None  # overlapping
        # a range, and the server can't format one: no answer, nothing sent
        selection = Range(Position(1, 0), Position(1, 1))
        assert await ask(api, Format(buffer=a, options=OPTIONS, range=selection)) is None
        assert server.messages("textDocument/rangeFormatting") == []


@async_test
async def test_format_range() -> None:
    def ranged(params: Any) -> Any:
        assert params["range"] == lsp_range(1, 0, 1, 1)
        return [{"range": lsp_range(1, 0, 1, 1), "newText": "Y"}]

    host = LspHost(TREE, lambda s: s.on("textDocument/rangeFormatting", ranged),
                   capabilities={"textDocumentSync": TEXT_SYNC, "documentRangeFormattingProvider": True})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        await provided(api, Format, a)
        selection = Range(Position(1, 0), Position(1, 1))
        assert await ask(api, Format(buffer=a, options=OPTIONS, range=selection)) == (TextEdit(selection, "Y"),)
        assert await ask(api, Format(buffer=a, options=OPTIONS)) is None  # whole-Buffer formatting isn't offered
        assert server.messages("textDocument/formatting") == []
