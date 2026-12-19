"""``ServerSpec.exclude``: a server is never asked an excluded Request
type, and a pair (Completions + ResolveCompletion, CodeActions +
RunCodeAction, PrepareRename + Rename) is excluded together."""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.runtime.provider import Request
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeActions,
    Completions,
    Hover,
    PrepareRename,
    Rename,
    ResolveCompletion,
    RunCodeAction,
    Symbols,
)
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from tests.unit.fakes.lsp import TEXT_SYNC, LspHost, answering, lsp_setup, opened, provided
from tests.unit.interfaces.harness import async_test, core

CAPS = {"textDocumentSync": TEXT_SYNC, "hoverProvider": True, "documentSymbolProvider": True,
        "renameProvider": {"prepareProvider": True}, "codeActionProvider": True,
        "completionProvider": {"resolveProvider": True}}
ALL = (Hover, Symbols, PrepareRename, Rename, CodeActions, RunCodeAction, Completions, ResolveCompletion)


@pytest.mark.parametrize(("exclude", "gone"), [
    ({Hover}, {Hover}),
    ({ResolveCompletion}, {Completions, ResolveCompletion}),
    ({CodeActions}, {CodeActions, RunCodeAction}),
    ({Rename}, {PrepareRename, Rename}),
])
@async_test
async def test_excluded_never_asked(exclude: set[type[Request[Any]]], gone: set[type[Request[Any]]]) -> None:
    spec = ServerSpec(("fake-ls",), (".git",), env={"PATH": "/usr/bin"}, exclude=frozenset(exclude))
    host = LspHost(capabilities=CAPS)
    async with core(lsp_setup(host, spec), attach=False) as (api, _):
        a, _ = await opened(api, host)
        await provided(api, Symbols, a)
        answered = {kind for kind in ALL if answering(api, kind, a)}
        assert answered == set(ALL) - gone
