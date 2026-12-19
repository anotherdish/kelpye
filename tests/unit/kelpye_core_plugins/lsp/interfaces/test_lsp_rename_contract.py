"""Rename from ``textDocument/rename``; PrepareRename only when the server
offers ``prepareProvider``. A bare range's placeholder is the text there;
``defaultBehavior`` or null is no answer."""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.text.text import Position, PositionEncoding, Range, TextEdit
from kelpye_core_plugins.lang.interfaces.edits import TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import PrepareRename, Rename, RenameTarget
from tests.unit.fakes.lsp import (
    TEXT_SYNC,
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

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "🙂 old\n".encode(), "/ws/b.tl": b"old\n"}


def caps(prepare: bool) -> dict[str, Any]:
    return {"textDocumentSync": TEXT_SYNC, "renameProvider": {"prepareProvider": True} if prepare else True}


@pytest.mark.parametrize(("reply", "expected"), [
    (lsp_range(0, 2, 0, 5), RenameTarget(Range(Position(0, 2), Position(0, 5)), "old")),
    ({"range": lsp_range(0, 2, 0, 5), "placeholder": "Old"}, RenameTarget(Range(Position(0, 2), Position(0, 5)), "Old")),
    ({"defaultBehavior": True}, None),
    (None, None),
])
@async_test
async def test_prepare_rename(reply: Any, expected: RenameTarget | None) -> None:
    host = LspHost(TREE, lambda s: s.on("textDocument/prepareRename", reply), encodings=("utf-32",),
                   capabilities=caps(True))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, PrepareRename, a)
        assert await ask(api, PrepareRename(buffer=a, position=Position(0, 3))) == expected


@async_test
async def test_no_prepare_provider_answers_rename_only() -> None:
    host = LspHost(TREE, capabilities=caps(False))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Rename, a)
        assert answering(api, PrepareRename, a) == []


@async_test
async def test_rename_edit_keeps_server_units_and_versions() -> None:
    def rename(params: Any) -> Any:
        assert params["newName"] == "new" and params["position"] == {"line": 0, "character": 3}
        return {"documentChanges": [
            {"textDocument": {"uri": uri("/ws/a.tl"), "version": 1}, "edits": [
                {"range": lsp_range(0, 3, 0, 6), "newText": "new"}]},
            {"textDocument": {"uri": uri("/ws/b.tl"), "version": None}, "edits": [
                {"range": lsp_range(0, 0, 0, 3), "newText": "new"}]}]}

    host = LspHost(TREE, lambda s: s.on("textDocument/rename", rename), encodings=("utf-16",),
                   capabilities=caps(False))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Rename, a)
        edit = await ask(api, Rename(buffer=a, position=Position(0, 2), new_name="new"))
        u16 = PositionEncoding.UTF16
        assert edit == WorkspaceEdit((
            TextFileEdit(location=at("/ws/a.tl"), version=1,
                         edits=(TextEdit(Range(Position(0, 3), Position(0, 6)), "new"),), units=u16),
            TextFileEdit(location=at("/ws/b.tl"), version=None,
                         edits=(TextEdit(Range(Position(0, 0), Position(0, 3)), "new"),), units=u16)))


@pytest.mark.security
@async_test
async def test_rename_with_a_bad_uri_is_refused_whole() -> None:
    reply = {"changes": {uri("/ws/a.tl"): [{"range": lsp_range(0, 0, 0, 1), "newText": "x"}],
                         "untitled:evil": [{"range": lsp_range(0, 0, 0, 1), "newText": "x"}]}}
    host = LspHost(TREE, lambda s: s.on("textDocument/rename", reply), capabilities=caps(False))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Rename, a)
        assert await ask(api, Rename(buffer=a, position=Position(0, 2), new_name="x")) is None
