"""``JsonRpc`` (lsp/interfaces/jsonrpc.py): the Content-Length framer and
the request/response bookkeeping.

Server bytes are bounded before they are buffered: a header is searched for
only within MAX_HEADER_BYTES, and a body is read only once its declared
length is known to be within ``max_message_bytes``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeIs

from kelpye_core_plugins.lsp.interfaces.jsonrpc import (
    MAX_HEADER_BYTES,
    ConnectionLost,
    ErrorCode,
    Json,
    JsonRpc,
    NotificationHandler,
    ProtocolViolation,
    RequestHandler,
    RpcError,
    Trace,
)

log = logging.getLogger(__name__)

_SEPARATOR = b"\r\n\r\n"
_LENGTH = re.compile(rb"[0-9]{1,10}")
_CANCEL = "$/cancelRequest"

type Id = int | str


def _is_id(value: object) -> TypeIs[Id]:
    return type(value) is int or type(value) is str  # bool is an int subclass: not an id


def _reject_constant(name: str) -> Json:
    raise ValueError(f"{name} is not JSON")


def _parse(body: bytes) -> dict[str, Json]:
    """One message body as a JSON-RPC object, or ProtocolViolation."""
    try:
        message = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, RecursionError) as e:  # UnicodeDecodeError is a ValueError
        raise ProtocolViolation(f"body is not JSON ({type(e).__name__})") from None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ProtocolViolation("body is not a JSON-RPC 2.0 message")
    if "method" in message:
        if not isinstance(message["method"], str) or "result" in message or "error" in message:
            raise ProtocolViolation("malformed request or notification")
        if "id" in message and not _is_id(message["id"]):
            raise ProtocolViolation("malformed request id")
        return message
    error = message.get("error")
    if ("result" in message) == ("error" in message) or not (_is_id(message.get("id")) or message.get("id") is None):
        raise ProtocolViolation("malformed response")
    if "error" in message and not (isinstance(error, dict) and type(error.get("code")) is int
                                   and isinstance(error.get("message"), str)):
        raise ProtocolViolation("malformed error response")
    return message


class Connection(JsonRpc):
    def __init__(self, read: AsyncIterator[bytes], write: Callable[[bytes], Awaitable[None]], *,
                 max_message_bytes: int, trace: Trace | None) -> None:
        self._read = read
        self._write = write
        self._max = max_message_bytes
        self._trace = trace
        self._ids = itertools.count(1)
        self._pending: dict[Id, asyncio.Future[Json]] = {}
        self._serving: dict[Id, asyncio.Task[None]] = {}
        self._requests: dict[str, RequestHandler] = {}
        self._notifications: dict[str, NotificationHandler] = {}
        self._outbox: deque[bytes] = deque()
        self._writer: asyncio.Task[None] | None = None
        self._ended: ConnectionLost | None = None
        self._ended_event = asyncio.Event()

    # --- outgoing ---------------------------------------------------------------------------------

    async def request(self, method: str, params: Json) -> Json:
        if self._ended is not None:
            raise ConnectionLost(self._ended.reason)
        id = next(self._ids)
        reply: asyncio.Future[Json] = asyncio.get_running_loop().create_future()
        self._pending[id] = reply
        try:
            self._send({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
        except BaseException:
            del self._pending[id]
            raise
        try:
            return await reply
        except asyncio.CancelledError:
            if self._pending.pop(id, None) is not None:  # still unanswered: tell the server
                try:
                    self.notify(_CANCEL, {"id": id})
                except Exception:  # the cancellation propagates, not a failure to say so
                    log.exception("couldn't send %s for %s", _CANCEL, method)
            raise

    def notify(self, method: str, params: Json) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _send(self, message: dict[str, Json]) -> None:
        """Serialize now (so the caller sees errors and later mutation can't leak in) and
        queue: one writer task drains the queue, so messages go out in call order."""
        if self._ended is not None:
            return
        body = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        if self._trace is not None:
            self._trace("send", message)
        self._outbox.append(b"Content-Length: %d\r\n\r\n" % len(body) + body)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.get_running_loop().create_task(self._drain())

    async def _drain(self) -> None:
        while self._outbox:
            try:
                await self._write(self._outbox.popleft())
            except Exception as e:  # noqa: BLE001 - any transport failure (local pipe or remote Host) ends it
                self._outbox.clear()
                self._end(ConnectionLost(f"write failed: {type(e).__name__}: {e}"))
                return

    # --- handlers ---------------------------------------------------------------------------------

    def on_request(self, method: str, fn: RequestHandler) -> None:
        self._requests[method] = fn

    def on_notification(self, method: str, fn: NotificationHandler) -> None:
        self._notifications[method] = fn

    # --- incoming ---------------------------------------------------------------------------------

    async def run(self) -> None:
        if self._ended is not None:
            return
        reading = asyncio.ensure_future(self._read_loop())
        ending = asyncio.ensure_future(self._ended_event.wait())
        try:
            await asyncio.wait((reading, ending), return_when=asyncio.FIRST_COMPLETED)
        finally:
            ending.cancel()
            reading.cancel()  # no-op once it finished
        if reading.done():
            reading.result()  # re-raises a ProtocolViolation

    async def _read_loop(self) -> None:
        try:
            await self._read_frames()
        except ProtocolViolation as e:
            self._end(e)
            raise
        finally:
            self._end(ConnectionLost("the server closed the connection"))  # no-op if already ended

    async def _read_frames(self) -> None:
        buf = bytearray()
        while True:
            scanned = 0
            while (end := buf.find(_SEPARATOR, max(0, scanned - 3), MAX_HEADER_BYTES)) < 0:
                if len(buf) >= MAX_HEADER_BYTES:
                    raise ProtocolViolation(f"header longer than {MAX_HEADER_BYTES} bytes")
                scanned = len(buf)
                if not await self._fill(buf):
                    return
            length = self._content_length(bytes(buf[:end]))  # checked before any body is read
            del buf[:end + len(_SEPARATOR)]
            while len(buf) < length:
                if not await self._fill(buf):
                    return
            message = _parse(bytes(buf[:length]))
            del buf[:length]
            if self._trace is not None:
                self._trace("recv", message)
            self._dispatch(message)

    async def _fill(self, buf: bytearray) -> bool:
        chunk = await anext(self._read, None)
        if chunk is None:
            return False
        buf += chunk
        return True

    def _content_length(self, header: bytes) -> int:
        length: int | None = None
        for line in header.split(b"\r\n"):
            name, colon, value = line.partition(b":")
            if not colon:
                raise ProtocolViolation("malformed header line")
            if name.strip().lower() != b"content-length":
                continue
            if length is not None or not _LENGTH.fullmatch(value := value.strip()):
                raise ProtocolViolation("malformed Content-Length")
            length = int(value)
        if length is None:
            raise ProtocolViolation("missing Content-Length")
        if length > self._max:
            raise ProtocolViolation(f"message of {length} bytes is over the {self._max} byte limit")
        return length

    def _dispatch(self, message: dict[str, Json]) -> None:
        method, params, id = message.get("method"), message.get("params"), message.get("id")
        if isinstance(method, str):
            if _is_id(id):
                self._serving[id] = asyncio.get_running_loop().create_task(self._answer(id, method, params))
            else:
                self._notified(method, params)
        elif _is_id(id):
            reply = self._pending.pop(id, None)  # None: a late reply to a cancelled request
            if reply is None or reply.done():
                return
            if isinstance(error := message.get("error"), dict):
                code, text = error["code"], error["message"]
                assert isinstance(code, int) and isinstance(text, str)  # checked by _parse
                reply.set_exception(RpcError(code, text, error.get("data")))
            else:
                reply.set_result(message.get("result"))

    def _notified(self, method: str, params: Json) -> None:
        if method == _CANCEL and isinstance(params, dict) and _is_id(id := params.get("id")):
            if (task := self._serving.get(id)) is not None:
                task.cancel()
            return
        if (fn := self._notifications.get(method)) is None:
            return
        try:
            fn(params)
        except Exception:  # a handler bug must not end the connection
            log.exception("lsp notification handler for %s failed", method)

    async def _answer(self, id: Id, method: str, params: Json) -> None:
        error: dict[str, Json]
        try:
            fn = self._requests.get(method)
            if fn is None:
                raise RpcError(ErrorCode.METHOD_NOT_FOUND, f"unhandled method: {method}")
            self._send({"jsonrpc": "2.0", "id": id, "result": await fn(params)})
            return
        except RpcError as e:
            error = {"code": e.code, "message": e.message}
            if e.data is not None:
                error["data"] = e.data
        except asyncio.CancelledError:
            if self._ended is not None:
                raise
            error = {"code": ErrorCode.REQUEST_CANCELLED, "message": "cancelled"}
        except Exception:
            log.exception("lsp request handler for %s failed", method)
            error = {"code": ErrorCode.INTERNAL_ERROR, "message": "internal error"}
        finally:
            if self._serving.get(id) is asyncio.current_task():
                del self._serving[id]
        self._send({"jsonrpc": "2.0", "id": id, "error": error})

    # --- ending -----------------------------------------------------------------------------------

    def close(self, reason: str) -> None:
        self._end(ConnectionLost(reason))

    def _end(self, error: ConnectionLost) -> None:
        if self._ended is not None:
            return
        self._ended = error
        pending, self._pending = self._pending, {}
        for reply in pending.values():
            if not reply.done():
                reply.set_exception(ConnectionLost(error.reason))
        for task in self._serving.values():
            task.cancel()
        self._ended_event.set()
