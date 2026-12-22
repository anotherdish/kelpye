"""FileMoveEdits from ``workspace/willRenameFiles``, and
``workspace/didRenameFiles`` after the move, for files the server's filters
cover."""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.runtime.provider import Miss
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.lang.interfaces.edits import TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import FileMoveEdits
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
from tests.unit.interfaces.harness import async_test, core, edit

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"import b\n", "/ws/b.tl": b"old\n", "/ws/b.txt": b"t"}
WILL, DID = "workspace/willRenameFiles", "workspace/didRenameFiles"
MOVE = FileMoveEdits(source=at("/ws/b.tl"), target=at("/ws/c.tl"))
REPLY = {"documentChanges": [
    {"textDocument": {"uri": uri("/ws/a.tl"), "version": None}, "edits": [
        {"range": lsp_range(0, 7, 0, 8), "newText": "c"}]},
    {"textDocument": {"uri": uri("/ws/b.tl"), "version": None}, "edits": []}]}


def wants(pattern: str = "**/*.tl", **more: Any) -> dict[str, Any]:
    return {"filters": [{"scheme": "file", "pattern": {"glob": pattern, **more}}]}


def caps(will: Any = None, did: Any = None) -> dict[str, Any]:
    ops = {k: v for k, v in (("willRename", will), ("didRename", did)) if v is not None}
    return {"textDocumentSync": TEXT_SYNC, "workspace": {"fileOperations": ops}}


@async_test
async def test_answers_the_servers_edits_with_the_version_it_has_of_an_open_buffer() -> None:
    host = LspHost(TREE, lambda s: s.on(WILL, REPLY), encodings=("utf-32",), capabilities=caps(wants()))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        edit(a, Position(1, 0), "x")
        await provided(api, FileMoveEdits, a)
        assert await ask(api, MOVE, a) == WorkspaceEdit((
            TextFileEdit(location=at("/ws/a.tl"), version=a.version,
                         edits=(TextEdit(Range(Position(0, 7), Position(0, 8)), "c"),)),))
        [sent] = server.messages(WILL)
        assert sent["params"] == {"files": [{"oldUri": uri("/ws/b.tl"), "newUri": uri("/ws/c.tl")}]}


@pytest.mark.parametrize("will", [
    wants("**/*.py"), wants(matches="folder"), wants("**/*.TL"),
    {"filters": [{"scheme": "untitled", "pattern": {"glob": "**"}}]},
])
@async_test
async def test_a_file_no_filter_covers_isnt_asked_about(will: Any) -> None:
    host = LspHost(TREE, lambda s: s.on(WILL, REPLY), capabilities=caps(will))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        await provided(api, FileMoveEdits, a)
        assert await ask(api, MOVE, a) is None and server.messages(WILL) == []


@async_test
async def test_a_filter_may_ignore_case() -> None:
    host = LspHost(TREE, lambda s: s.on(WILL, REPLY), capabilities=caps(wants("**/*.TL", options={"ignoreCase": True})))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, FileMoveEdits, a)
        assert await ask(api, MOVE, a) is not None


@async_test
async def test_a_server_without_the_capability_provides_nothing() -> None:
    host = LspHost(TREE, capabilities=caps())
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        assert answering(api, FileMoveEdits, a) == []
        [init] = server.messages("initialize")
        assert init["params"]["capabilities"]["workspace"]["fileOperations"] == {
            "dynamicRegistration": False, "willRename": True, "didRename": True}


@pytest.mark.security
@async_test
async def test_an_edit_that_cant_be_used_is_an_error_not_nothing() -> None:
    bad = {"changes": {"untitled:evil": [{"range": lsp_range(0, 0, 0, 1), "newText": "x"}]}}
    host = LspHost(TREE, lambda s: s.on(WILL, bad), capabilities=caps(wants()))
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, FileMoveEdits, a)
        async with api.ask(MOVE, at=a) as asking:
            assert await asking.collect() == []
            assert list(asking.misses.values()) == [Miss.ERROR]


@async_test
async def test_a_moved_file_is_announced_if_the_server_asks_for_it() -> None:
    host = LspHost(TREE, capabilities=caps(did=wants()))
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        await api.buffers.move(at("/ws/b.txt"), at("/ws/c.txt"))
        await api.buffers.move(at("/ws/b.tl"), at("/ws/c.tl"))
        [sent] = await server.wait_for(DID)
        assert sent["params"] == {"files": [{"oldUri": uri("/ws/b.tl"), "newUri": uri("/ws/c.tl")}]}
