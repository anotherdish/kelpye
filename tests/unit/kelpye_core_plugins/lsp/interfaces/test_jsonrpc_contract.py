"""``JsonRpc`` (lsp/interfaces/jsonrpc.py): LSP's base protocol between
kelpye and one untrusted server. The test is the server side: it writes raw
bytes and reads what the connection sends with its own framer
(``tests/unit/fakes/lsp.py``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from kelpye_core_plugins.lsp.interfaces.jsonrpc import (
    MAX_HEADER_BYTES,
    ConnectionLost,
    ErrorCode,
    Json,
    JsonRpc,
    ProtocolViolation,
    RpcError,
    connect,
)
from tests.unit.fakes.lsp import Framer, frame
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import until

LIMIT = 1024 * 1024


class Peer:
    """The server end: ``feed`` bytes to the connection, ``sent`` is what it wrote."""

    def __init__(self, *, limit: int = LIMIT) -> None:
        self._in: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._framer = Framer()
        self.sent: list[Json] = []
        self._changed = asyncio.Event()
        self.pulled = 0  # chunks the connection has taken from ``read``
        self.traced: list[tuple[str, Json]] = []
        self.rpc: JsonRpc = connect(self._read(), self._write, max_message_bytes=limit,
                                    trace=lambda d, m: self.traced.append((d, m)))

    async def _read(self) -> AsyncIterator[bytes]:
        while (chunk := await self._in.get()) is not None:
            self.pulled += 1
            yield chunk

    async def _write(self, data: bytes) -> None:
        self.sent.extend(self._framer.feed(data))
        self._changed.set()

    def feed(self, *chunks: bytes) -> None:
        for c in chunks:
            self._in.put_nowait(c)

    def eof(self) -> None:
        self._in.put_nowait(None)

    async def next(self, count: int = 1) -> list[Json]:
        async def wait() -> list[Json]:
            while len(self.sent) < count:
                self._changed.clear()
                await self._changed.wait()
            return self.sent[:count]

        return await asyncio.wait_for(wait(), 2)


def response(id: Json, result: Json) -> bytes:
    return frame({"jsonrpc": "2.0", "id": id, "result": result})


def note(method: str, params: Json = None) -> bytes:
    return frame({"jsonrpc": "2.0", "method": method, "params": params})


async def ended(peer: Peer) -> BaseException | None:
    """Run the read loop to its end: None if it returned, else what it raised."""
    try:
        await asyncio.wait_for(peer.rpc.run(), 2)
    except ConnectionLost as e:
        return e
    return None


@async_test
async def test_roundtrip_split_and_coalesced_chunks() -> None:
    peer = Peer()
    got: list[Json] = []
    peer.rpc.on_notification("n", got.append)
    reader = asyncio.ensure_future(peer.rpc.run())
    ask = asyncio.ensure_future(peer.rpc.request("q", {"text": "naïve 😀"}))
    [req] = await peer.next()
    assert req["jsonrpc"] == "2.0" and req["method"] == "q" and req["params"] == {"text": "naïve 😀"}
    data = response(req["id"], "réponse 😀") + note("n", 1) + note("n", "€")
    peer.feed(*(data[i:i + 1] for i in range(len(data))))  # every byte alone, even inside UTF-8 sequences
    assert await asyncio.wait_for(ask, 2) == "réponse 😀"
    peer.feed(note("n", 2) + note("n", 3) + note("n", {"deep": [1, 2]}))  # three in one chunk
    peer.eof()
    assert await asyncio.wait_for(reader, 2) is None
    assert got == [1, "€", 2, 3, {"deep": [1, 2]}]
    assert [d for d, _ in peer.traced].count("recv") == 6 and ("send", req) in peer.traced


@pytest.mark.security
@async_test
async def test_oversize_content_length_closes_without_reading_body() -> None:
    peer = Peer(limit=100)
    pending = asyncio.ensure_future(peer.rpc.request("q", None))
    await peer.next()
    peer.feed(b"Content-Length: 101\r\n\r\n")  # one over: the body is never asked for
    error = await ended(peer)
    assert isinstance(error, ProtocolViolation)
    assert peer.pulled == 1
    with pytest.raises(ConnectionLost):
        await asyncio.wait_for(pending, 2)
    peer.feed(b"x" * 101)
    assert peer.pulled == 1


@pytest.mark.security
@pytest.mark.parametrize("header", [
    b"X-Padding: " + b"a" * MAX_HEADER_BYTES + b"\r\n",  # no end of header within the limit
    b"Content-Type: application/vscode-jsonrpc\r\n\r\n",  # no Content-Length
    b"Content-Length: ten\r\n\r\n",
    b"Content-Length: -1\r\n\r\n",
    b"Content-Length: 1e3\r\n\r\n",
    b"Content-Length 5\r\n\r\n",
    b"Content-Length: 2\r\nContent-Length: 3\r\n\r\n",
], ids=["oversize", "missing", "word", "negative", "float", "no-colon", "twice"])
@async_test
async def test_oversize_or_malformed_header_closes(header: bytes) -> None:
    peer = Peer()
    peer.feed(header, b"{}" + b" " * 64)
    assert isinstance(await ended(peer), ProtocolViolation)
    with pytest.raises(ConnectionLost):
        await asyncio.wait_for(peer.rpc.request("q", None), 2)


@pytest.mark.security
@pytest.mark.parametrize("body", [
    b"{not json",
    b"\xff\xfe{}",  # not UTF-8
    b"[1, 2]",  # JSON, not a message
    b"[" * 100_000 + b"]" * 100_000,  # nested past any recursion limit
    json.dumps({"jsonrpc": "2.0", "id": 1, "result": None, "method": 7}).encode(),
], ids=["syntax", "encoding", "array", "deep", "bad-method"])
@async_test
async def test_bad_json_and_deep_nesting_close_not_crash(body: bytes) -> None:
    peer = Peer()
    peer.feed(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    assert isinstance(await ended(peer), ProtocolViolation)


@async_test
async def test_pending_requests_fail_on_eof() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    a = asyncio.ensure_future(peer.rpc.request("a", None))
    b = asyncio.ensure_future(peer.rpc.request("b", None))
    await peer.next(2)
    peer.eof()
    await asyncio.wait_for(reader, 2)
    for task in (a, b):
        with pytest.raises(ConnectionLost):
            await asyncio.wait_for(task, 2)
    with pytest.raises(ConnectionLost):
        await asyncio.wait_for(peer.rpc.request("c", None), 2)


@async_test
async def test_close_fails_pending_with_reason_and_ends_run() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    a = asyncio.ensure_future(peer.rpc.request("a", None))
    await peer.next()
    peer.rpc.close("stopping")
    peer.rpc.close("again")
    with pytest.raises(ConnectionLost) as lost:
        await asyncio.wait_for(a, 2)
    assert lost.value.reason == "stopping"
    await asyncio.wait_for(reader, 2)


@async_test
async def test_cancel_sends_cancelRequest_and_drops_late_reply() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    slow = asyncio.ensure_future(peer.rpc.request("slow", None))
    [req] = await peer.next()
    slow.cancel()
    _, cancel = await peer.next(2)
    assert cancel["method"] == "$/cancelRequest" and cancel["params"] == {"id": req["id"]} and "id" not in cancel
    peer.feed(response(req["id"], "late"))
    fast = asyncio.ensure_future(peer.rpc.request("fast", None))
    *_, req2 = await peer.next(3)
    assert req2["id"] != req["id"]
    peer.feed(response(req2["id"], "ok"))
    assert await asyncio.wait_for(fast, 2) == "ok"
    assert not reader.done()
    peer.eof()
    await asyncio.wait_for(reader, 2)


@async_test
async def test_unknown_request_gets_method_not_found() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    peer.feed(frame({"jsonrpc": "2.0", "id": "x1", "method": "made/up", "params": {}}))
    [reply] = await peer.next()
    assert reply["id"] == "x1" and reply["error"]["code"] == ErrorCode.METHOD_NOT_FOUND and "result" not in reply
    peer.eof()
    await asyncio.wait_for(reader, 2)


@async_test
async def test_unknown_notification_ignored() -> None:
    peer = Peer()
    got: list[Json] = []
    peer.rpc.on_notification("known", got.append)
    reader = asyncio.ensure_future(peer.rpc.run())
    peer.feed(note("made/up", {"x": 1}), note("$/whatever"), note("known", 1))
    peer.eof()
    assert await asyncio.wait_for(reader, 2) is None
    assert got == [1] and peer.sent == []


@async_test
async def test_notify_order_preserved_relative_to_request() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    peer.rpc.notify("didChange", 1)
    ask = asyncio.ensure_future(peer.rpc.request("hover", None))
    await asyncio.sleep(0)
    peer.rpc.notify("didChange", 2)
    sent = await peer.next(3)
    assert [m["method"] for m in sent] == ["didChange", "hover", "didChange"]
    assert [m.get("params") for m in sent if m["method"] == "didChange"] == [1, 2]
    peer.feed(response(sent[1]["id"], None))
    assert await asyncio.wait_for(ask, 2) is None
    peer.eof()
    await asyncio.wait_for(reader, 2)


@async_test
async def test_slow_server_request_does_not_block_reads() -> None:
    peer = Peer()
    release = asyncio.Event()
    noted: list[Json] = []

    async def slow(params: Json) -> Json:
        await release.wait()
        return {"echo": params}

    peer.rpc.on_request("slow", slow)
    peer.rpc.on_notification("n", noted.append)
    reader = asyncio.ensure_future(peer.rpc.run())
    peer.feed(frame({"jsonrpc": "2.0", "id": 9, "method": "slow", "params": 1}), note("n", "after"))
    await until(lambda: noted == ["after"], timeout=2)
    assert peer.sent == []
    release.set()
    [reply] = await peer.next()
    assert reply == {"jsonrpc": "2.0", "id": 9, "result": {"echo": 1}}
    peer.eof()
    await asyncio.wait_for(reader, 2)


@async_test
async def test_handler_error_becomes_error_response() -> None:
    peer = Peer()

    async def refuse(params: Json) -> Json:
        raise RpcError(ErrorCode.INVALID_PARAMS, "no", {"why": 1})

    peer.rpc.on_request("r", refuse)
    reader = asyncio.ensure_future(peer.rpc.run())
    peer.feed(frame({"jsonrpc": "2.0", "id": 1, "method": "r", "params": None}))
    [reply] = await peer.next()
    assert reply["error"] == {"code": ErrorCode.INVALID_PARAMS, "message": "no", "data": {"why": 1}}
    peer.eof()
    await asyncio.wait_for(reader, 2)


@async_test
async def test_error_response_raises_rpc_error() -> None:
    peer = Peer()
    reader = asyncio.ensure_future(peer.rpc.run())
    ask = asyncio.ensure_future(peer.rpc.request("q", None))
    [req] = await peer.next()
    peer.feed(frame({"jsonrpc": "2.0", "id": req["id"],
                     "error": {"code": ErrorCode.CONTENT_MODIFIED, "message": "stale", "data": [1]}}))
    with pytest.raises(RpcError) as err:
        await asyncio.wait_for(ask, 2)
    assert (err.value.code, err.value.message, err.value.data) == (ErrorCode.CONTENT_MODIFIED, "stale", [1])
    assert not reader.done()
    peer.eof()
    await asyncio.wait_for(reader, 2)

