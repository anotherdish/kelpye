"""Dynamic registration (``LanguageClient.options`` / ``on_registrations``):
a server's ``client/registerCapability`` adds options for honoured methods,
bounded, for the run it was made in."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from lsprotocol import types as lsp

from kelpye.interfaces.runtime.events import ProvidersChanged
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.lang.interfaces.requests import Definition, Hover
from kelpye_core_plugins.lsp.interfaces.client import MAX_REGISTRATIONS, Clients, LanguageClient
from kelpye_core_plugins.lsp.interfaces.registrations import HONOURED
from tests.unit.fakes.lsp import (
    SERVER,
    FakeLanguageServer,
    FakeRpcError,
    LspHost,
    answering,
    ask,
    lsp_setup,
    opened,
    provided,
)
from tests.unit.interfaces.harness import async_test, core, logged
from tests.unit.interfaces.ui.ui_helpers import until

INVALID_PARAMS = -32602
CAPABILITIES = {"textDocumentSync": 2, "hoverProvider": True, "renameProvider": {"prepareProvider": True},
                "definitionProvider": False}
TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"a\n", "/ws/b.tl": b"b\n"}


def registration(id: str, method: str, options: Any = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": id, "method": method}
    if options is not None:
        out["registerOptions"] = options
    return out


async def register(server: FakeLanguageServer, *registrations: dict[str, Any]) -> Any:
    return await asyncio.wait_for(server.request("client/registerCapability",
                                                 {"registrations": list(registrations)}), 2)


async def unregister(server: FakeLanguageServer, *ids: tuple[str, str]) -> Any:
    return await asyncio.wait_for(server.request("client/unregisterCapability", {
        "unregisterations": [{"id": i, "method": m} for i, m in ids]}), 2)


async def running(api: PluginApi, b: Buffer) -> LanguageClient:
    clients = api.service(Clients)
    await until(lambda: bool(clients.for_buffer(b)))
    [c] = clients.for_buffer(b)
    return c


def tl_only(pattern: str = "**/a.tl") -> dict[str, Any]:
    return {"documentSelector": [{"pattern": pattern}]}


@async_test
async def test_static_capabilities() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        c = await running(api, b)
        assert isinstance(c.options(lsp.TEXT_DOCUMENT_HOVER, b), lsp.HoverOptions)  # true: empty options
        rename = c.options(lsp.TEXT_DOCUMENT_RENAME, b)
        assert isinstance(rename, lsp.RenameOptions) and rename.prepare_provider
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION, b) is None  # false
        assert c.options(lsp.TEXT_DOCUMENT_REFERENCES) is None  # absent
        assert c.options("custom/thing") is None


@async_test
async def test_registration_adds_options_for_matching_buffers() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        bb, _ = await opened(api, host, "/ws/b.tl")
        c = await running(api, a)
        assert await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION, tl_only()),
                              registration("f1", lsp.TEXT_DOCUMENT_FORMATTING)) is None
        assert isinstance(c.options(lsp.TEXT_DOCUMENT_DEFINITION, a), lsp.DefinitionRegistrationOptions)
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION, bb) is None  # the selector doesn't cover it
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION) is not None  # any Buffer
        assert c.options(lsp.TEXT_DOCUMENT_FORMATTING, bb) is not None  # no selector: every document
        await unregister(server, ("d1", lsp.TEXT_DOCUMENT_DEFINITION))
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION, a) is None
        assert c.options(lsp.TEXT_DOCUMENT_FORMATTING, bb) is not None


@async_test
async def test_registration_options_converted() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        await register(server, registration("c1", lsp.TEXT_DOCUMENT_COMPLETION,
                                            {"documentSelector": None, "triggerCharacters": ["."]}))
        completion = c.options(lsp.TEXT_DOCUMENT_COMPLETION, a)
        assert isinstance(completion, lsp.CompletionRegistrationOptions)
        assert list(completion.trigger_characters or ()) == ["."]


@pytest.mark.security
@async_test
async def test_unknown_methods_accepted_not_honoured() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        assert "workspace/didChangeWatchedFiles" not in HONOURED
        assert await register(server, registration("w1", "workspace/didChangeWatchedFiles", {"watchers": []}),
                              registration("x1", "custom/thing", {"anything": 1})) is None
        assert c.options("workspace/didChangeWatchedFiles") is None and c.options("custom/thing") is None
        log = api.buffers.named(c.status.log)
        assert log is not None and "workspace/didChangeWatchedFiles" in str(log.text)


@pytest.mark.security
@async_test
async def test_duplicate_or_over_limit_refused_whole() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        await register(server, registration("h1", lsp.TEXT_DOCUMENT_HOVER))
        with pytest.raises(FakeRpcError) as e:
            await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION),
                           registration("h1", lsp.TEXT_DOCUMENT_HOVER))
        assert e.value.code == INVALID_PARAMS
        with pytest.raises(FakeRpcError) as e:
            await register(server, registration("d2", lsp.TEXT_DOCUMENT_DEFINITION),
                           registration("d2", lsp.TEXT_DOCUMENT_DEFINITION))
        assert e.value.code == INVALID_PARAMS
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION) is None  # nothing of a refused request is kept

        many = [registration(f"r{i}", lsp.TEXT_DOCUMENT_REFERENCES) for i in range(MAX_REGISTRATIONS)]
        with pytest.raises(FakeRpcError) as e:
            await register(server, *many)  # one is already kept: over the limit
        assert e.value.code == INVALID_PARAMS
        assert c.options(lsp.TEXT_DOCUMENT_REFERENCES) is None
        await register(server, *many[1:])
        assert c.options(lsp.TEXT_DOCUMENT_REFERENCES) is not None


@pytest.mark.security
@async_test
async def test_malformed_options_refused() -> None:
    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        with pytest.raises(FakeRpcError) as e:
            await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION, {"documentSelector": 7}))
        assert e.value.code == INVALID_PARAMS
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION) is None


@async_test
async def test_registrations_reset_on_restart_and_listeners_end_with_run() -> None:
    calls: list[str] = []

    def feature(client: LanguageClient, registrar: Registrar) -> None:
        n = len([x for x in calls if x == "run"])
        calls.append("run")
        client.on_registrations(lambda: calls.append(f"changed-{n}"))

    host = LspHost(TREE, capabilities=CAPABILITIES)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        clients = api.service(Clients)
        clients.add_feature(feature)
        c = await running(api, a)
        await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION))
        assert calls == ["run", "changed-0"]
        await unregister(server, ("d1", lsp.TEXT_DOCUMENT_DEFINITION))
        assert calls == ["run", "changed-0", "changed-0"]
        await unregister(server, ("nope", lsp.TEXT_DOCUMENT_DEFINITION))  # nothing changed
        await register(server, registration("x", "custom/thing"))  # not honoured: nothing changed
        await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION))
        assert calls == ["run", "changed-0", "changed-0", "changed-0"]

        await clients.restart(c.key)
        c = await running(api, a)
        new = host.server
        assert new is not server
        await new.until(lambda: len(new.documents) == 1)
        assert c.options(lsp.TEXT_DOCUMENT_DEFINITION) is None
        await register(new, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION))  # the old id is free again
        assert calls[-2:] == ["run", "changed-1"]


@pytest.mark.parametrize("method", sorted(HONOURED))
@async_test
async def test_every_honoured_method_registers(method: str) -> None:
    host = LspHost(TREE, capabilities={"textDocumentSync": 2})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        c = await running(api, a)
        options = {"commands": ["x"]} if method == lsp.WORKSPACE_EXECUTE_COMMAND else None
        assert c.options(method, a) is None
        await register(server, registration("r", method, options))
        assert c.options(method, a) is not None


# --- the Providers registrations make -------------------------------------------------------------


@async_test
async def test_registering_adds_a_provider_and_unregistering_withdraws_it() -> None:
    host = LspHost(TREE, capabilities={"textDocumentSync": 2})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        assert answering(api, Hover, a) == []
        await register(server, registration("h1", lsp.TEXT_DOCUMENT_HOVER))
        ref = await provided(api, Hover, a)
        assert ref.name == SERVER
        assert any(r.event.added and r.event.provider == ref for r in logged(api, ProvidersChanged))
        await register(server, registration("d1", lsp.TEXT_DOCUMENT_DEFINITION))  # another family
        assert answering(api, Hover, a) == [ref]  # unchanged: not re-registered
        await unregister(server, ("h1", lsp.TEXT_DOCUMENT_HOVER))
        await until(lambda: answering(api, Hover, a) == [])
        assert any(not r.event.added and r.event.provider == ref for r in logged(api, ProvidersChanged))
        assert answering(api, Definition, a)


@async_test
async def test_selector_limits_the_buffers_answered() -> None:
    host = LspHost(TREE, capabilities={"textDocumentSync": 2})
    host.script = lambda s: s.on("textDocument/hover", {"contents": "hi"})
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        b, _ = await opened(api, host, "/ws/b.tl")
        await register(server, registration("h1", lsp.TEXT_DOCUMENT_HOVER, tl_only("**/a.tl")))
        await provided(api, Hover, a)
        assert await ask(api, Hover(buffer=a, position=Position(0, 0))) is not None
        assert await ask(api, Hover(buffer=b, position=Position(0, 0))) is None
        assert len(server.messages("textDocument/hover")) == 1  # nothing sent for b
