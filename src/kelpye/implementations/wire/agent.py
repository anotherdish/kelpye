"""The core's side of an Agent Session connection (rpc ``Agent`` in
proto/kelpye/v1/editor.proto, ui/agent.py).

1. ``Core.attach_agent`` runs while the connection is watched: the agent
   closing it cancels the attach, which withdraws the prompt, and any
   message before ``AgentWelcome`` is a protocol error.
2. Once approved, ``AgentWelcome`` is sent. Each ``ToolCall`` then runs in
   its own task through ``AgentChannel.call`` and is answered with exactly
   one ``ToolResult``; ``CancelCall`` cancels the task's work, which is
   answered with an error result. ``updates()`` is forwarded as it comes.
3. The connection ends when the agent closes it, breaks the protocol, or
   the session ends (``Exit``). The channel is closed in every case.

Each frame is written whole with one ``write``, so concurrent writers
never interleave; each waits for the transport to drain, so an agent that
stops reading holds at most ``MAX_PENDING_CALLS`` results in memory.

Only reasons and message kinds are logged, never arguments or results.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from kelpye.implementations.wire.convert import (
    AgentReply,
    AgentWelcome,
    CallResult,
    CancelCall,
    ToolCall,
    decode_agent,
    encode_reply,
    parse_json,
)
from kelpye.implementations.wire.framing import ProtocolError, frame, parse, read_body
from kelpye.interfaces.ui import agent as agent_contract
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.agent import (
    MAX_ARGS_BYTES,
    MAX_PENDING_CALLS,
    AgentChannel,
    AgentHello,
    AgentRefused,
    JsonObject,
    Peer,
    ToolResult,
)
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Core, Exit, ProtocolMismatch
from kelpye.v1 import editor_pb2 as pb

log = logging.getLogger("kelpye.wire")

_CANCELLED = ToolResult.text("cancelled", error=True)
_TOO_LARGE = ToolResult.text("the result is too large to send", error=True)


def _decode(body: bytes) -> AgentHello | ToolCall | CancelCall:
    return decode_agent(parse(body, pb.AgentMsg))


def _misplaced(body: bytes) -> ProtocolError:
    """The error for a message that arrived before ``AgentWelcome``."""
    if isinstance(_decode(body), AgentHello):
        return ProtocolError("a second AgentHello")
    return ProtocolError("a message before AgentWelcome")


def _args(args_json: str) -> JsonObject:
    if len(args_json.encode()) > MAX_ARGS_BYTES:
        raise ValueError("the arguments are over MAX_ARGS_BYTES")
    args = parse_json(args_json)
    if not isinstance(args, dict):
        raise ValueError("the arguments aren't a JSON object")
    return args


async def _write(writer: asyncio.StreamWriter, reply: AgentReply) -> None:
    writer.write(frame(encode_reply(reply)))
    await writer.drain()


async def serve_agent(
    core: Core, hello: AgentHello, peer: Peer | None, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Run one agent connection after its ``AgentHello``. Raises
    ProtocolError for the caller to answer with ``Exit``.
    """
    attached = await _attach(core, hello, peer, reader, writer)
    if attached is None:
        return
    channel, first = attached
    try:
        await _write(writer, AgentWelcome(PROTOCOL_VERSION, channel.label, tuple(channel.tools())))
        await _Connection(channel, reader, writer).run(first)
    finally:
        first.cancel()
        await channel.close()


async def _attach(
    core: Core, hello: AgentHello, peer: Peer | None, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[AgentChannel, asyncio.Task[bytes | None]] | None:
    """The approved channel and the read already under way, or None once a
    refusal is answered or the agent has gone.
    """
    attach = asyncio.create_task(core.attach_agent(hello, peer=peer), name="wire agent attach")
    watch = asyncio.create_task(read_body(reader), name="wire agent watch")
    approved = False
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(agent_contract.ATTACH_SECONDS + contract.HANDSHAKE_SECONDS):
                await asyncio.wait({attach, watch}, return_when=asyncio.FIRST_COMPLETED)
        if watch.done():
            body = watch.result()
            if body is not None:
                raise _misplaced(body)
            log.info("an agent left while its attach was pending")
        elif not attach.done():
            await _write_exit(writer, Exit("no answer to the attach in time"))
        else:
            try:
                channel = attach.result()
            except AgentRefused as e:
                log.info("refused an agent: %s", e)
                await _write_exit(writer, Exit(str(e)))
            except (ProtocolMismatch, RuntimeError) as e:
                log.info("refused an agent: %s", e)
                await _write_exit(writer, Exit(str(e), error=True))
            else:
                approved = True
                return channel, watch
        return None
    finally:
        if not approved:
            # Cancelling the attach withdraws the prompt; one approved meanwhile is closed.
            for task in (attach, watch):
                task.cancel()
            await asyncio.gather(attach, watch, return_exceptions=True)
            if not attach.cancelled() and attach.exception() is None:
                await attach.result().close()


async def _write_exit(writer: asyncio.StreamWriter, exit: Exit) -> None:
    with contextlib.suppress(ConnectionError):
        await _write(writer, exit)


class _Connection:
    """An approved session's message loop."""

    def __init__(self, channel: AgentChannel, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._channel = channel
        self._reader = reader
        self._writer = writer
        self._calls: dict[int, asyncio.Task[None]] = {}  # until its result is written
        self._work: dict[int, asyncio.Task[ToolResult]] = {}  # until its result is known

    async def run(self, first: asyncio.Task[bytes | None]) -> None:
        reading = asyncio.create_task(self._read(first), name="wire agent reader")
        updating = asyncio.create_task(self._updates(), name="wire agent updates")
        try:
            await asyncio.wait({reading, updating}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            tasks = [reading, updating, *self._calls.values(), *self._work.values()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if reading.done() and not reading.cancelled() and (error := reading.exception()) is not None:
            raise error
        if updating.done() and not updating.cancelled() and (error := updating.exception()) is not None:
            raise error

    async def _read(self, first: asyncio.Task[bytes | None]) -> None:
        body = await first
        while body is not None:
            msg = _decode(body)
            if isinstance(msg, AgentHello):
                raise ProtocolError("a second AgentHello")
            if isinstance(msg, ToolCall):
                self._start(msg)
            elif (work := self._work.get(msg.request)) is not None:
                work.cancel()
            body = await read_body(self._reader)

    def _start(self, call: ToolCall) -> None:
        if call.request in self._calls:
            raise ProtocolError("a request number already in use")
        if len(self._calls) >= MAX_PENDING_CALLS:
            raise ProtocolError("over MAX_PENDING_CALLS unfinished calls")
        work = asyncio.create_task(self._result(call.tool, call.args_json), name="wire agent call")
        self._work[call.request] = work  # now, so a CancelCall read next finds it
        task = asyncio.create_task(self._answer(call.request, work))
        self._calls[call.request] = task
        task.add_done_callback(lambda t: self._calls.pop(call.request) if self._calls.get(call.request) is t else None)

    async def _answer(self, request: int, work: asyncio.Task[ToolResult]) -> None:
        try:
            result = await work
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():  # the connection is ending
                raise
            result = _CANCELLED
        finally:
            self._work.pop(request, None)
        try:
            data = frame(encode_reply(CallResult(request, result)))
        except ProtocolError:
            data = frame(encode_reply(CallResult(request, _TOO_LARGE)))
        with contextlib.suppress(ConnectionError):  # the reader sees the connection end too
            self._writer.write(data)
            await self._writer.drain()

    async def _result(self, tool: str, args_json: str) -> ToolResult:
        try:
            args = _args(args_json)
        except ValueError as e:
            return ToolResult.text(str(e), error=True)
        try:
            return await self._channel.call(tool, args)
        except RuntimeError:
            return ToolResult.text("the session has ended", error=True)
        except Exception:
            log.exception("an agent tool call failed")  # a core bug: call returns errors as results
            return ToolResult.text("internal error", error=True)

    async def _updates(self) -> None:
        async for update in self._channel.updates():
            await _write(self._writer, update)
            if isinstance(update, Exit):
                return
