"""JSON-RPC 2.0 over LSP's base protocol (``Content-Length`` framed
messages), between kelpye and one language server process.

It sees only JSON values, never lsprotocol types. Everything the server
sends is untrusted: a frame over ``max_message_bytes``, a header over
``MAX_HEADER_BYTES``, a malformed header or a body that isn't a JSON object
ends the connection with ``ProtocolViolation`` rather than raising
anywhere else.

Notifications from the server are handled in arrival order, on the read
loop. Each request from the server runs as its own task, so a slow handler
never holds up reading.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from enum import IntEnum
from typing import Protocol

MAX_HEADER_BYTES = 8192
"""The most bytes a frame's header may take, ``\\r\\n\\r\\n`` included."""

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]
type RequestHandler = Callable[[Json], Awaitable[Json]]
"""Answers one request from the server; raises RpcError for an error response."""
type NotificationHandler = Callable[[Json], None]
type Trace = Callable[[str, Json], None]
"""Called with ``"send"`` or ``"recv"`` and each whole message."""


class ErrorCode(IntEnum):
    PARSE_ERROR = -32700
    INVALID_REQUEST = -32600
    METHOD_NOT_FOUND = -32601
    INVALID_PARAMS = -32602
    INTERNAL_ERROR = -32603
    REQUEST_CANCELLED = -32800
    CONTENT_MODIFIED = -32801
    SERVER_CANCELLED = -32802
    REQUEST_FAILED = -32803


class RpcError(Exception):
    """An error response, from the server or for it."""

    def __init__(self, code: int, message: str, data: Json = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data


class ConnectionLost(Exception):
    """The connection ended; every pending request fails with it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ProtocolViolation(ConnectionLost):
    """The server broke the framing or sent something that isn't JSON-RPC;
    the connection is closed."""


class JsonRpc(Protocol):
    async def request(self, method: str, params: Json) -> Json:
        """Send a request and wait for its result. Raises RpcError for an
        error response and ConnectionLost once the connection ends.
        Cancelling the caller sends ``$/cancelRequest``; a reply that comes
        later is dropped.
        """
        ...

    def notify(self, method: str, params: Json) -> None:
        """Queue a notification. Messages go out in the order ``notify`` and
        ``request`` were called. Does nothing once the connection ended.
        """
        ...

    def on_request(self, method: str, fn: RequestHandler) -> None:
        """Answer the server's ``method`` requests with ``fn``, replacing any
        earlier handler. A request with no handler gets METHOD_NOT_FOUND."""
        ...

    def on_notification(self, method: str, fn: NotificationHandler) -> None:
        """Handle the server's ``method`` notifications, replacing any earlier
        handler. One with no handler is ignored."""
        ...

    async def run(self) -> None:
        """Read and dispatch until the stream ends or ``close``: then return.
        Raises ProtocolViolation for a violation (see the module doc). Either
        way, pending requests fail with ConnectionLost. Call it once.
        """
        ...

    def close(self, reason: str) -> None:
        """End the connection: pending and later requests fail with
        ConnectionLost(``reason``) and ``run`` returns. Twice does nothing."""
        ...


def connect(
    read: AsyncIterator[bytes],
    write: Callable[[bytes], Awaitable[None]],
    *,
    max_message_bytes: int,
    trace: Trace | None = None,
) -> JsonRpc:
    """A connection reading frames from ``read`` and writing them with
    ``write``. Frames whose body exceeds ``max_message_bytes`` end it."""
    from kelpye_core_plugins.lsp.implementations.jsonrpc import Connection

    return Connection(read, write, max_message_bytes=max_message_bytes, trace=trace)
