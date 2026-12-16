"""A Client's side of the wire: a ``Core`` and ``Session`` that talk to a
core over its Unix socket (ui/client.py ``connect``).

Before anything is sent, the socket, its directory and the directories
above it pass the same checks as in ``serve``, and the process listening
must belong to this user: a fake core could otherwise ask for the
clipboard or drive a Browser.

Writes go straight to the socket, one at a time, inputs ahead of any
reports waiting for their turn; ``send`` and ``report`` return once the
transport has room again, so a core that stops reading slows its Client
rather than growing its memory. ``output()`` reads the socket directly,
with no buffer in between, so a Client that stops reading slows the core's
writer the same way. Everything read is checked by ``convert`` and has the
text-safety rules applied again (``textsafe.safe_output``).

An Agent Session's connection (``attach_agent``) is read by one task that
routes each ``ToolResult`` to its call and queues the updates. Calls are
numbered in the order made and hold a slot, up to ``MAX_PENDING_CALLS``,
until their result arrives, so cancelling one (``CancelCall``) never lets
the core count more. Tool results are passed on unchanged: they are for
the agent, not for display. An ``Exit`` reason and the label get the
text-safety rules.

A Visit's connection (``visit``) is read only for ``Visited`` and then,
by ``Visiting.wait``, for ``done``; ``close`` closes it, which stops the
core's wait.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import weakref
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path

from kelpye.implementations.textsafe import safe_output, sanitize
from kelpye.implementations.wire import unix
from kelpye.implementations.wire.convert import (
    AgentWelcome,
    CallResult,
    CancelCall,
    ToolCall,
    Visited,
    Welcome,
    decode_reply,
    decode_server,
    decode_visit_reply,
    dump_json,
    encode_agent,
    encode_client,
    encode_visit,
)
from kelpye.implementations.wire.framing import ProtocolError, frame, read_message
from kelpye.interfaces.ui import agent as agent_contract
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.agent import (
    MAX_PENDING_CALLS,
    AgentHello,
    AgentRefused,
    AgentUpdate,
    JsonObject,
    Peer,
    ToolResult,
    ToolsChanged,
    ToolSpec,
)
from kelpye.interfaces.ui.client import (
    ClientId,
    ClientInput,
    ClientReport,
    Exit,
    Hello,
    ProtocolMismatch,
    ServerOutput,
    VisitDone,
)
from kelpye.interfaces.ui.embed import EmbedKind
from kelpye.interfaces.ui.visit import Visit
from kelpye.v1 import editor_pb2 as pb

log = logging.getLogger("kelpye.wire")

CLOSE_SECONDS = 2.0
"""How long ``close`` waits for the core to finish with the session."""


class RemoteSession:
    """Implements ``client.Session`` over one connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, id: ClientId) -> None:
        self._reader = reader
        self._writer = writer
        self._id = id
        self._seq = 0
        self._turn = asyncio.Condition()
        self._writing = False
        self._inputs_waiting = 0
        self._closed = False  # by close(), or the connection ended
        self._reading = False
        self._ended = asyncio.Event()  # the core's end of the stream was reached

    @property
    def id(self) -> ClientId:
        return self._id

    async def _write(self, data: bytes, *, input: bool) -> int | None:
        """Write one framed message when it is this writer's turn, inputs
        before reports. Returns the input's number (0 for a report), or
        None if the connection is closed.
        """
        async with self._turn:
            self._inputs_waiting += input
            try:
                await self._turn.wait_for(
                    lambda: self._closed or (not self._writing and (input or not self._inputs_waiting))
                )
            finally:
                self._inputs_waiting -= input
            if self._closed:
                return None
            self._writing = True
            if input:
                self._seq += 1  # numbered in the order written, as the core numbers them
            seq = self._seq if input else 0
        try:
            self._writer.write(data)
            await self._writer.drain()
        except ConnectionError:
            self._closed = True
            return None
        finally:
            async with self._turn:
                self._writing = False
                self._turn.notify_all()
        return seq

    async def send(self, input: ClientInput) -> int:
        data = frame(encode_client(input))
        seq = None if self._closed else await self._write(data, input=True)
        if seq is None:
            raise RuntimeError("the session is closed")
        return seq

    async def report(self, report: ClientReport) -> None:
        data = frame(encode_client(report))
        if not self._closed:
            await self._write(data, input=False)

    async def output(self) -> AsyncIterator[ServerOutput]:
        if self._reading:
            raise RuntimeError("output() is already being read")
        self._reading = True
        ended = False
        try:
            while True:
                try:
                    msg = await read_message(self._reader, pb.ServerMsg)
                    out = None if msg is None else decode_server(msg)
                except (ProtocolError, ConnectionError) as e:
                    log.warning("the core broke the protocol: %s", e)
                    out = None
                if out is None:
                    ended = True
                    return
                if isinstance(out, Welcome):
                    log.warning("the core broke the protocol: a second Welcome")
                    ended = True
                    return
                yield safe_output(out)
                if isinstance(out, Exit):
                    ended = True
                    return
        finally:
            self._reading = False
            if ended:
                self._ended.set()
                await self._shut()

    async def _shut(self) -> None:
        self._closed = True
        async with self._turn:
            self._turn.notify_all()
        self._writer.close()

    async def close(self) -> None:
        """Close our end for writing, wait for the core to detach this
        Client and close its end, then close the connection.
        """
        if self._closed and self._writer.is_closing():
            return
        self._closed = True
        async with self._turn:
            self._turn.notify_all()
        with contextlib.suppress(OSError):
            if self._writer.can_write_eof():
                self._writer.write_eof()
        try:
            async with asyncio.timeout(CLOSE_SECONDS):
                if self._reading:
                    await self._ended.wait()
                else:
                    while not self._ended.is_set() and await read_message(self._reader, pb.ServerMsg) is not None:
                        pass
        except (TimeoutError, ProtocolError, ConnectionError):
            pass
        self._ended.set()
        self._writer.close()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._writer.wait_closed()


class RemoteAgentChannel:
    """Implements ``agent.AgentChannel`` over one connection."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, welcome: AgentWelcome,
        ended: Callable[[RemoteAgentChannel], None],
    ) -> None:
        self._reader = reader
        self._ended = ended
        self._writer = writer
        self._label = sanitize(welcome.label)
        self._tools = welcome.tools
        self._next = 0
        self._slots = asyncio.Semaphore(MAX_PENDING_CALLS)
        self._pending: dict[int, asyncio.Future[ToolResult]] = {}
        self._updates: asyncio.Queue[AgentUpdate | None] = asyncio.Queue()
        self._iterated = False
        self._closed = False
        self._reading = asyncio.create_task(self._read(), name="wire agent reader")

    @property
    def label(self) -> str:
        return self._label

    def tools(self) -> Sequence[ToolSpec]:
        return self._tools

    async def call(self, tool: str, args: JsonObject) -> ToolResult:
        if self._closed:
            raise RuntimeError("the agent channel is closed")
        try:
            args_json = dump_json(args)
        except (ValueError, TypeError):
            return ToolResult.text("the arguments aren't JSON", error=True)
        if not args_json.startswith("{"):
            return ToolResult.text("the arguments aren't a JSON object", error=True)
        await self._slots.acquire()
        if self._closed:
            self._slots.release()
            raise RuntimeError("the agent channel is closed")
        self._next += 1
        request = self._next
        try:
            data = frame(encode_agent(ToolCall(request, tool, args_json)))
        except ProtocolError:
            self._slots.release()
            return ToolResult.text("the call doesn't fit in a message", error=True)
        result: asyncio.Future[ToolResult] = asyncio.get_running_loop().create_future()
        self._pending[request] = result  # holds the slot until its result arrives
        try:
            self._writer.write(data)
            await self._writer.drain()
            return await asyncio.shield(result)
        except asyncio.CancelledError:
            if not result.done() and not self._closed:
                result.cancel()
                with contextlib.suppress(ConnectionError, ProtocolError):
                    self._writer.write(frame(encode_agent(CancelCall(request))))
            raise
        except ConnectionError:
            raise RuntimeError("the agent channel is closed") from None

    async def _read(self) -> None:
        ending = Exit("the connection to the core closed", error=True)
        try:
            while (msg := await read_message(self._reader, pb.AgentReply)) is not None:
                reply = decode_reply(msg)
                if isinstance(reply, CallResult):
                    result = self._pending.pop(reply.request, None)
                    if result is None:
                        raise ProtocolError("a result for no call")
                    self._slots.release()
                    if not result.done():
                        result.set_result(reply.result)
                elif isinstance(reply, ToolsChanged):
                    self._tools = reply.tools
                    self._updates.put_nowait(reply)
                elif isinstance(reply, Exit):
                    ending = Exit(sanitize(reply.reason), reply.error)
                    break
                else:
                    raise ProtocolError("a second AgentWelcome")
        except (ProtocolError, ConnectionError) as e:
            log.warning("the core broke the protocol: %s", e)
        finally:
            if not self._closed:
                self._updates.put_nowait(ending)
            self._end()

    def _end(self) -> None:
        self._closed = True
        self._updates.put_nowait(None)
        for result in self._pending.values():
            if not result.done():
                result.set_exception(RuntimeError("the agent channel is closed"))
            self._slots.release()
        self._pending.clear()
        self._writer.close()
        self._ended(self)

    async def updates(self) -> AsyncIterator[AgentUpdate]:
        if self._iterated:
            raise RuntimeError("updates() can be iterated only once")
        self._iterated = True
        while (update := await self._updates.get()) is not None:
            yield update

    async def close(self) -> None:
        """Close our end for writing and give the core ``CLOSE_SECONDS`` to
        end the session and close its end.
        """
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(OSError):
            if self._writer.can_write_eof():
                self._writer.write_eof()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CLOSE_SECONDS):
                await asyncio.shield(self._reading)
        self._reading.cancel()
        await asyncio.gather(self._reading, return_exceptions=True)
        self._writer.close()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._writer.wait_closed()


class RemoteVisiting:
    """Implements ``visit.Visiting`` over one connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client: ClientId | None,
                 wait: bool) -> None:
        self._reader = reader
        self._writer = writer
        self._client = client
        self._wait = wait and client is not None
        if not self._wait:
            writer.close()

    @property
    def client(self) -> ClientId | None:
        return self._client

    async def wait(self) -> bool:
        if not self._wait:
            raise ValueError("this Visit doesn't wait")
        try:
            msg = await read_message(self._reader, pb.VisitReply)
            reply = None if msg is None else decode_visit_reply(msg)
        except (ProtocolError, ConnectionError) as e:
            log.warning("the core broke the protocol: %s", e)
            reply = None
        finally:
            self._writer.close()
        return isinstance(reply, VisitDone) and reply.ok

    async def close(self) -> None:
        self._writer.close()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_SECONDS):
                await self._writer.wait_closed()


class RemoteCore:
    """Implements ``client.Core`` for a core reached through ``connect``."""

    def __init__(self, socket: Path) -> None:
        self._socket = socket
        self._sessions: weakref.WeakSet[RemoteSession] = weakref.WeakSet()
        self._agents: set[RemoteAgentChannel] = set()  # held, as the core holds its sessions, until they end
        self._closed = False

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        if self._closed:
            raise RuntimeError("the core is closed")
        path = unix.secure_path(self._socket, create=False)
        unix.check_socket(path)
        reader, writer = await asyncio.open_unix_connection(str(path))
        try:
            if unix.peer_uid(writer.get_extra_info("socket")) != os.getuid():
                raise PermissionError(f"the process serving {path} belongs to another user")
        except BaseException:
            writer.transport.abort()
            raise
        return reader, writer

    async def attach_agent(self, hello: AgentHello, *, peer: Peer | None = None) -> RemoteAgentChannel:
        reader, writer = await self._open()
        try:
            writer.write(frame(encode_agent(hello)))
            await writer.drain()
            async with asyncio.timeout(agent_contract.ATTACH_SECONDS + contract.HANDSHAKE_SECONDS):
                msg = await read_message(reader, pb.AgentReply)
            if msg is None:
                raise AgentRefused("the core closed the connection without answering")
            reply = decode_reply(msg)
            if isinstance(reply, Exit):
                raise AgentRefused(sanitize(reply.reason))
            if not isinstance(reply, AgentWelcome):
                raise ProtocolError("expected AgentWelcome")
            if reply.protocol_version != hello.protocol_version:
                raise ProtocolMismatch(f"protocol {reply.protocol_version} isn't {hello.protocol_version}")
        except BaseException:
            writer.transport.abort()  # while asking, this withdraws the prompt
            raise
        channel = RemoteAgentChannel(reader, writer, reply, self._agents.discard)
        self._agents.add(channel)
        return channel

    async def attach(self, hello: Hello) -> RemoteSession:
        if EmbedKind.TERMINAL in hello.embeds:  # the core would refuse it too
            raise ValueError("a Client can't draw Terminal Embeds: the core draws them")
        reader, writer = await self._open()
        try:
            writer.write(frame(encode_client(hello)))
            await writer.drain()
            async with asyncio.timeout(contract.HANDSHAKE_SECONDS):
                msg = await read_message(reader, pb.ServerMsg)
            if msg is None:
                raise ConnectionResetError("the core closed the connection without answering Hello")
            reply = decode_server(msg)
            if isinstance(reply, Exit):
                raise ProtocolMismatch(safe_output(reply).reason)  # type: ignore[union-attr]
            if not isinstance(reply, Welcome):
                raise ProtocolError("expected Welcome")
            if reply.protocol_version != hello.protocol_version:
                raise ProtocolMismatch(f"protocol {reply.protocol_version} isn't {hello.protocol_version}")
        except BaseException:
            writer.transport.abort()
            raise
        session = RemoteSession(reader, writer, reply.client_id)
        self._sessions.add(session)
        return session

    async def visit(self, request: Visit, *, peer: Peer | None = None) -> RemoteVisiting:
        reader, writer = await self._open()
        try:
            writer.write(frame(encode_visit(request)))
            await writer.drain()
            async with asyncio.timeout(contract.HANDSHAKE_SECONDS):
                msg = await read_message(reader, pb.VisitReply)
            if msg is None:
                raise ConnectionResetError("the core closed the connection without answering the Visit")
            reply = decode_visit_reply(msg)
            if isinstance(reply, Exit):
                raise ProtocolMismatch(sanitize(reply.reason))
            if not isinstance(reply, Visited):
                raise ProtocolError("expected Visited")
        except BaseException:
            writer.transport.abort()
            raise
        return RemoteVisiting(reader, writer, reply.client, request.wait)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await asyncio.gather(*(s.close() for s in [*self._sessions, *self._agents]), return_exceptions=True)


async def connect(socket: Path) -> RemoteCore:
    path = unix.secure_path(socket, create=False)
    unix.check_socket(path)
    return RemoteCore(socket)
