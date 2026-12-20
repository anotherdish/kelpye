"""The core's side of the wire: one connection is one Session, one Agent
Session or one Visit (ui/client.py ``serve``).

Per connection:

1. The peer's user id must be ours, or the connection closes with no reply.
2. The first message, decoded as ``Opening``, must arrive within
   ``HANDSHAKE_SECONDS``. An ``AgentHello`` hands the connection to
   ``wire/agent.py``, and a ``Visit`` to ``wire/visit.py``, each with the
   peer process looked up (``unix.peer``). A ``Hello`` is answered by attaching the Client, with ``Welcome``, or by
   refusing it, with ``Exit``.
3. Two tasks then run until either ends. The reader decodes each message
   and never waits for the Session: each input's ``Session.send`` starts
   in its own task as soon as it is read, so a C-g read behind a full
   Session cancels the busy command at once, as it does in process.
   ``send`` numbers inputs in the order it is called, so the Client's
   order is kept. A Client with ``MAX_PENDING_INPUTS`` sends already
   waiting has broken the protocol. Reports go to ``Session.report``. The
   writer encodes ``Session.output()`` and waits for the transport to
   drain after each message.
4. When the Client closes its end or breaks the protocol, the Session
   closes and the writer gets ``CLOSE_SECONDS`` to flush what is left. A
   ProtocolError is answered with ``Exit(reason, error=True)`` if the
   writer is free.

Spans, owned by ``"core"``, go to the served core's Tracer:
``wire.handshake``, ``wire.connection`` for an attached Client's whole
connection, ``wire.agent`` for an Agent Session's, ``wire.visit`` for a
Visit's, and ``wire.decode`` and ``wire.encode`` for each message. Each
is a root, so the Profile shows them while the connection is still open.
With profiling off they cost one check.

Only reasons and message kinds are logged, never contents: a message can
carry a secret Prompt's keys.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import os
from pathlib import Path

from kelpye.implementations.core.session import SessionImpl
from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.implementations.core.interfaces.trace import Tracer
from kelpye.implementations.wire import unix
from kelpye.implementations.wire.agent import serve_agent
from kelpye.implementations.wire.visit import serve_visit
from kelpye.implementations.wire.convert import Welcome, decode_client, decode_opening, encode_server
from kelpye.implementations.wire.framing import ProtocolError, frame, parse, read_body
from kelpye.interfaces.runtime.events import DetachReason
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.agent import AgentHello
from kelpye.interfaces.ui.client import (
    PROTOCOL_VERSION,
    ClientInput,
    ClientReport,
    CloseRequested,
    Core,
    Exit,
    Hello,
    MAX_PENDING_INPUTS,
    Mouse,
    ProtocolMismatch,
    Resize,
    ServerOutput,
    Session,
    TextInput,
    WindowFocus,
)
from kelpye.interfaces.ui.keymap import Key
from kelpye.interfaces.ui.visit import Visit
from kelpye.v1 import editor_pb2 as pb

log = logging.getLogger("kelpye.wire")

MAX_CONNECTIONS = 64
CLOSE_SECONDS = 2.0
"""How long a closing connection may take to flush and close."""

_INPUTS = (Key, Mouse, Resize, TextInput, WindowFocus, CloseRequested)
_NULL = contextlib.nullcontext()


class ServerImpl:
    """Implements ``client.Server``."""

    def __init__(self, core: Core, listener: unix.Listener, tracer: Tracer) -> None:
        self._core = core
        self._listener = listener
        self._tracer = tracer
        self._handlers: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        self._closed = False

    @property
    def socket(self) -> Path:
        return self._listener.path

    async def start(self) -> None:
        # The Listener removes the socket itself, after checking it is still ours.
        self._server = await asyncio.start_unix_server(self._accept, sock=self._listener.sock, cleanup_socket=False)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._server is not None:
            self._server.close()
        for task in list(self._handlers):
            task.cancel()
        await asyncio.gather(*self._handlers, return_exceptions=True)
        self._listener.close()
        if self._server is not None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CLOSE_SECONDS):
                    await self._server.wait_closed()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        if self._closed or len(self._handlers) >= MAX_CONNECTIONS:
            log.warning("refused a connection: %s", "closing" if self._closed else "too many connections")
            writer.transport.abort()
            return
        self._handlers.add(task)
        try:
            await serve_connection(self._core, reader, writer, self._tracer)
        finally:
            self._handlers.discard(task)


async def serve(core: Core, socket: Path) -> ServerImpl:
    if not unix.can_check_peers():
        raise OSError("this platform can't check a Unix socket peer's user id")
    server = ServerImpl(core, unix.Listener(socket), _tracer_of(core))
    try:
        await server.start()
    except BaseException:
        server._listener.close()
        raise
    from kelpye.implementations.core.core import Core as CoreImpl

    if isinstance(core, CoreImpl) and core.socket is None:
        core.socket = server.socket
    return server


def _tracer_of(core: Core) -> Tracer:
    """The core's own Tracer when ``core`` is a core in this process, so wire
    spans join its Profile; otherwise one that never records.
    """
    from kelpye.implementations.core.core import Core as CoreImpl

    return core.tracer if isinstance(core, CoreImpl) else OtelTracer()


def _span(tracer: Tracer, name: str, **attrs: str) -> contextlib.AbstractContextManager[object]:
    """A span, or nothing at all while not recording."""
    return tracer.span(name, owner="core", event=None, **attrs) if tracer.recording else _NULL


async def serve_connection(
    core: Core, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tracer: Tracer
) -> None:
    """Run one connection to the end, then close it."""
    try:
        sock = writer.get_extra_info("socket")
        try:
            uid = unix.peer_uid(sock)
        except OSError:
            uid = None
        if uid != os.getuid():
            log.warning("refused a connection from user %s", uid)
            return
        session: Session | None = None
        with _span(tracer, "wire.handshake"):
            async with asyncio.timeout(contract.HANDSHAKE_SECONDS):
                body = await read_body(reader)
            if body is None:
                return
            first = decode_opening(parse(body, pb.Opening))
            if isinstance(first, Hello):
                session = await _handshake(core, first, writer)
        if isinstance(first, AgentHello):
            with _span(tracer, "wire.agent"):
                await serve_agent(core, first, unix.peer(sock), reader, writer)
        elif isinstance(first, Visit):
            with _span(tracer, "wire.visit"):
                await serve_visit(core, first, unix.peer(sock), reader, writer)
        elif session is not None:
            with _span(tracer, "wire.connection", **{"kelpye.client": str(session.id)}):
                await _run(session, reader, writer, tracer)
    except ProtocolError as e:
        log.info("closing a connection: %s", e)
        await _try_write(writer, Exit(str(e), error=True))
    except (ConnectionError, TimeoutError) as e:
        log.info("closing a connection: %s", type(e).__name__)
    finally:
        await _close_writer(writer)


async def _handshake(core: Core, hello: Hello, writer: asyncio.StreamWriter) -> Session | None:
    try:
        session = await core.attach(hello)
    except (ProtocolMismatch, RuntimeError, ValueError) as e:
        log.info("refused a Hello: %s", e)
        await _try_write(writer, Exit(str(e), error=True))
        return None
    try:
        writer.write(frame(encode_server(Welcome(PROTOCOL_VERSION, session.id))))
        await writer.drain()
    except BaseException:
        await session.close()
        raise
    return session


async def _run(session: Session, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, tracer: Tracer) -> None:
    # A fresh context, so each message's span is a root and not a child of
    # ``wire.connection``, which ends only when the connection does.
    fresh = contextvars.Context()
    reading = asyncio.create_task(_read(session, reader, tracer), name=f"wire reader of {session.id}", context=fresh)
    writing = asyncio.create_task(
        _write(session, writer, tracer), name=f"wire writer of {session.id}", context=fresh.copy()
    )
    error: BaseException | None = None
    try:
        await asyncio.wait({reading, writing}, return_when=asyncio.FIRST_COMPLETED)
        if reading.done() and not reading.cancelled():
            error = reading.exception()
        await _close(session, "dropped" if isinstance(error, ProtocolError) else "closed")
        if not writing.done():
            await asyncio.wait({writing}, timeout=CLOSE_SECONDS)
    finally:
        for task in (reading, writing):
            task.cancel()
        await asyncio.gather(reading, writing, return_exceptions=True)
        await session.close()
    failed = writing.exception() if writing.done() and not writing.cancelled() else None
    if failed is not None and not isinstance(failed, ConnectionError):
        log.error("writing to %s failed", session.id, exc_info=failed)  # a core bug, such as an unencodable value
        await _try_write(writer, Exit("internal error", error=True))
    elif isinstance(error, ProtocolError):
        log.info("%s broke the protocol: %s", session.id, error)
        await _try_write(writer, Exit(str(error), error=True))
    elif error is not None and not isinstance(error, (ConnectionError, RuntimeError)):
        log.error("reading from %s failed", session.id, exc_info=error)


async def _close(session: Session, reason: DetachReason) -> None:
    """``Session.close``, saying why for ``ClientDetached`` when the Session is the core's own."""
    if isinstance(session, SessionImpl):
        await session.close(reason)
    else:
        await session.close()


async def _read(session: Session, reader: asyncio.StreamReader, tracer: Tracer) -> None:
    """Hand each message to the Session until the Client closes its end
    (see the module docstring). Sends still waiting at the end are dropped
    with the Session.
    """
    sending: set[asyncio.Task[int]] = set()

    def sent(task: asyncio.Task[int]) -> None:
        sending.discard(task)
        failed = None if task.cancelled() else task.exception()
        if failed is not None and not isinstance(failed, RuntimeError):  # RuntimeError: the Session closed
            log.error("sending to %s failed", session.id, exc_info=failed)

    try:
        while (body := await read_body(reader)) is not None:
            x = _decode(tracer, body)
            if isinstance(x, Hello):
                raise ProtocolError("a second Hello")
            if isinstance(x, _INPUTS):
                if len(sending) >= MAX_PENDING_INPUTS:
                    raise ProtocolError("too many inputs waiting")
                task = asyncio.create_task(session.send(x))
                sending.add(task)
                task.add_done_callback(sent)
                await asyncio.sleep(0)  # let the send start (a C-g cancels here) before reading on
            else:
                await session.report(x)
    finally:
        for task in sending:
            task.cancel()
        await asyncio.gather(*sending, return_exceptions=True)


async def _write(session: Session, writer: asyncio.StreamWriter, tracer: Tracer) -> None:
    async for out in session.output():
        writer.write(_encode(tracer, out))
        await writer.drain()


def _decode(tracer: Tracer, body: bytes) -> Hello | ClientInput | ClientReport:
    if not tracer.recording:
        return decode_client(parse(body, pb.ClientMsg))
    with tracer.span("wire.decode", owner="core") as span:
        span.set("bytes", len(body))
        return decode_client(parse(body, pb.ClientMsg))


def _encode(tracer: Tracer, out: ServerOutput) -> bytes:
    if not tracer.recording:
        return frame(encode_server(out))
    with tracer.span("wire.encode", owner="core", **{"kelpye.message": type(out).__name__}) as span:
        data = frame(encode_server(out))
        span.set("bytes", len(data))
        return data


async def _try_write(writer: asyncio.StreamWriter, message: Exit) -> None:
    """Best effort: the peer may be gone or not reading."""
    with contextlib.suppress(Exception):
        writer.write(frame(encode_server(message)))
        async with asyncio.timeout(CLOSE_SECONDS):
            await writer.drain()


async def _close_writer(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        async with asyncio.timeout(CLOSE_SECONDS):
            await writer.wait_closed()
    except (TimeoutError, ConnectionError, OSError):
        writer.transport.abort()
