"""A server's unsolicited ``workspace/applyEdit``: confirmed by the user
only, asked by the labelled ``lsp:<server>`` owner and listing the files;
applied confined to the root with nothing to confirm in (so no deletes);
not applied without a Client, while another waits, or when its URIs don't
convert."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kelpye.interfaces.ui.prompt import USER
from kelpye_core_plugins.lsp.interfaces import LABEL_PREFIX
from tests.unit.fakes.lsp import SERVER, FakeLanguageServer, LspHost, P, lsp_range, lsp_setup, opened, uri
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import client, until

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"a\n", "/ws/b.tl": b"b\n", "/x.tl": b"x\n"}


def edit(*paths: str, label: str | None = "fix it") -> dict[str, Any]:
    out: dict[str, Any] = {"edit": {"changes": {uri(p): [{"range": lsp_range(0, 0, 0, 0), "newText": "E"}]
                                                for p in paths}}}
    if label is not None:
        out["label"] = label
    return out


def asked(server: FakeLanguageServer, params: dict[str, Any]) -> asyncio.Future[Any]:
    return asyncio.ensure_future(server.request("workspace/applyEdit", params))


async def prompted(api: Any) -> Any:
    await until(lambda: client(api).prompt.active is not None)
    return client(api).prompt.active


@pytest.mark.security
@async_test
async def test_confirmed_by_the_user_from_the_labelled_owner() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host)) as (api, d):
        assert d is not None
        a, server = await opened(api, host)
        reply = asked(server, edit("/ws/a.tl", "/ws/b.tl"))
        active = await prompted(api)
        assert active.answerer == USER and active.owner_label == f"{LABEL_PREFIX}{SERVER}"
        assert "fix it" in active.label and "/ws/a.tl" in active.label and "/ws/b.tl" in active.label
        await d.press("RET")
        assert (await asyncio.wait_for(reply, 5))["applied"] is True
        assert str(a.text) == "Ea\n"
        assert (await host.read(P("/ws/b.tl")))[0] == b"Eb\n"  # not open: opened, edited and saved


@pytest.mark.security
@async_test
async def test_declined_or_cancelled_not_applied() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host)) as (api, d):
        assert d is not None
        a, server = await opened(api, host)
        for keys in ("C-n RET", "C-g"):
            reply = asked(server, edit("/ws/a.tl"))
            await prompted(api)
            await d.press(keys)
            result = await asyncio.wait_for(reply, 5)
            assert result["applied"] is False and result["failureReason"]
            await until(lambda: client(api).prompt.active is None)
        assert str(a.text) == "a\n"


@pytest.mark.security
@async_test
async def test_another_waiting_is_refused() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host)) as (api, d):
        assert d is not None
        a, server = await opened(api, host)
        first = asked(server, edit("/ws/a.tl"))
        await prompted(api)
        second = await asyncio.wait_for(asked(server, edit("/ws/a.tl")), 5)
        assert second["applied"] is False and second["failureReason"]
        await d.press("RET")
        assert (await asyncio.wait_for(first, 5))["applied"] is True
        assert str(a.text) == "Ea\n"


@pytest.mark.security
@pytest.mark.parametrize("params", [
    edit("/x.tl"),  # outside the root
    {"edit": {"changes": {uri("/ws/a.tl"): [], "untitled:x": []}}},  # a URI that isn't a file
    {"edit": {"documentChanges": [{"kind": "delete", "uri": uri("/ws/b.tl")}]}},  # nothing to confirm a delete in
])
@async_test
async def test_refused_edits(params: dict[str, Any]) -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host)) as (api, d):
        assert d is not None
        _, server = await opened(api, host)
        reply = asked(server, params)
        await until(lambda: reply.done() or client(api).prompt.active is not None)
        if not reply.done():
            await d.press("RET")
        result = await asyncio.wait_for(reply, 5)
        assert result["applied"] is False and result["failureReason"]
        assert (await host.read(P("/ws/b.tl")))[0] == b"b\n"


@pytest.mark.security
@async_test
async def test_no_client_to_ask_not_applied() -> None:
    host = LspHost(TREE)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        result = await asyncio.wait_for(asked(server, edit("/ws/a.tl", label=None)), 5)
        assert result["applied"] is False and result["failureReason"]
        assert str(a.text) == "a\n"
