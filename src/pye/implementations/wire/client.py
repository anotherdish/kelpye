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
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import weakref
from collections.abc import AsyncIterator
from pathlib import Path

from pye.implementations.textsafe import safe_output
from pye.implementations.wire import unix
from pye.implementations.wire.convert import Welcome, decode_server, encode_client
from pye.implementations.wire.framing import ProtocolError, frame, read_message
from pye.interfaces.ui import client as contract
from pye.interfaces.ui.client import (
    ClientId,
    ClientInput,
    ClientReport,
    Exit,
    Hello,
    ProtocolMismatch,
    ServerOutput,
)
from pye.v1 import editor_pb2 as pb

log = logging.getLogger("pye.wire")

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


class RemoteCore:
    """Implements ``client.Core`` for a core reached through ``connect``."""

    def __init__(self, socket: Path) -> None:
        self._socket = socket
        self._sessions: weakref.WeakSet[RemoteSession] = weakref.WeakSet()
        self._closed = False

    async def attach(self, hello: Hello) -> RemoteSession:
        if self._closed:
            raise RuntimeError("the core is closed")
        path = unix.secure_path(self._socket, create=False)
        unix.check_socket(path)
        reader, writer = await asyncio.open_unix_connection(str(path))
        try:
            if unix.peer_uid(writer.get_extra_info("socket")) != os.getuid():
                raise PermissionError(f"the process serving {path} belongs to another user")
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

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await asyncio.gather(*(s.close() for s in list(self._sessions)), return_exceptions=True)


async def connect(socket: Path) -> RemoteCore:
    path = unix.secure_path(socket, create=False)
    unix.check_socket(path)
    return RemoteCore(socket)
