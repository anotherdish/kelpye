"""Static contract for lsp/interfaces, checked by ``pyrefly check tests/typing/*.py``.

Rejected (checked by hand, can't live in a passing file): ``request(HOVER,
CompletionParams(...))``.
"""

from __future__ import annotations

from typing import assert_type

from lsprotocol.types import Hover, HoverParams, HoverResponse, PublishDiagnosticsParams

from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import PositionEncoding
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    Feature,
    LanguageClient,
    Method,
    NotStarted,
)
from kelpye_core_plugins.lsp.interfaces.jsonrpc import Json, JsonRpc

HOVER: Method[HoverParams, Hover | None] = Method("textDocument/hover", HoverResponse)


async def hover(client: LanguageClient, params: HoverParams) -> None:
    assert_type(await client.request(HOVER, params, flush=None), Hover | None)
    assert_type(client.encoding, PositionEncoding)


def diagnostics(client: LanguageClient, registrar: Registrar) -> None:
    def on(params: PublishDiagnosticsParams) -> None:
        assert_type(params.uri, str)

    client.on_notification("textDocument/publishDiagnostics", PublishDiagnosticsParams, on)


FEATURE: Feature = diagnostics


async def start(clients: Clients, buffer: Buffer) -> None:
    result = await clients.start("pyright", buffer, None)
    assert_type(result, ClientKey | NotStarted)
    clients.add_feature(FEATURE).cancel()


async def rpc(conn: JsonRpc) -> None:
    assert_type(await conn.request("x", {"a": [1, None]}), Json)
