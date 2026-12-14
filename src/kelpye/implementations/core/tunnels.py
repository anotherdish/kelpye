"""Tunnels, core side (ui/client.py, runtime/command.py ``open_tunnel``).

A Tunnel joins a loopback listener on a Client's machine to a TCP port on
a Host. The core asks the Client to listen, then carries each connection
the Client accepts to ``Host.connect_tcp``.

Per connection, one task owned by the Tunnel's owner connects and then
runs two pumps, each bounded by ``TUNNEL_WINDOW_BYTES``:

- Host to Client: read only while the Client has acknowledged enough, and
  append to the connection's stream in the Session's bulk queue.
- Client to Host: hold what the Client sends (at most a window, or the
  connection is reset), write it, then acknowledge it with ``TunnelAck``.

``TunnelClosed(reset=False)`` is a half-close in either direction
(``ByteStream.close_write`` toward the Host); a connection ends once both
sides have sent it, or at once on a reset. Reports run synchronously in
``Session.report``, so they never wait on a Host.

A Tunnel closes, resetting its connections, on ``Tunnel.close``, when its
owner goes away, its Client detaches, its Host closes, or the core closes.

Spans: ``tunnel.open`` and ``tunnel.conn`` (a connection's whole life,
with ``tunnel.connect`` inside). Attributes are ``kelpye.host``, ``kelpye.port``
and byte counts, never data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any, TypeIs

from kelpye.implementations.core.owners import Owner, running
from kelpye.interfaces.hosts.host import ByteStream, Host, HostError
from kelpye.interfaces.hosts.location import HostId
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.client import (
    CHUNK_BYTES,
    MAX_TUNNEL_CONNS,
    MAX_TUNNELS,
    TunnelAck,
    TunnelClosed,
    TunnelConnected,
    TunnelData,
    TunnelId,
    TunnelListen,
    TunnelListening,
    TunnelStop,
)

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.tunnels")

type TunnelReport = TunnelListening | TunnelConnected | TunnelData | TunnelAck | TunnelClosed


def _int(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


@dataclass(eq=False)
class _Conn:
    tunnel: TunnelImpl
    id: int
    stream: ByteStream | None = None
    to_host: bytearray = field(default_factory=bytearray)
    to_host_ready: asyncio.Event = field(default_factory=asyncio.Event)
    client_eof: bool = False  # the Client sent TunnelClosed(reset=False)
    host_eof: bool = False  # the Host's side ended and the core passed it on
    held: int = 0  # bytes from the Client not yet written and acknowledged
    unacked: int = 0  # bytes sent to the Client not yet acknowledged
    window: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[Any] | None = None
    sent: int = 0
    received: int = 0
    done: bool = False


class TunnelImpl:
    """Implements ``Tunnel``."""

    def __init__(self, mgr: TunnelManager, client: ClientState, id: TunnelId, host: Host, port: int,
                 owner: Owner | None) -> None:
        self._mgr = mgr
        self.client = client
        self.id = id
        self.host_ = host
        self._port = port
        self.owner_ = owner
        self.listening: asyncio.Future[int | None] = asyncio.get_running_loop().create_future()
        self._local_port = 0
        self.conns: dict[int, _Conn] = {}
        self.last_conn = -1
        self.closed = False
        self.untrack: Any = lambda: None
        self.watcher: asyncio.Task[Any] | None = None

    @property
    def local_port(self) -> int:
        return self._local_port

    @property
    def host(self) -> HostId:
        return self.host_.id

    @property
    def port(self) -> int:
        return self._port

    @property
    def owner(self) -> str:
        return self.owner_.name if self.owner_ is not None else "user"

    async def close(self) -> None:
        tasks = self._mgr.close_now(self)
        await asyncio.gather(*tasks, return_exceptions=True)

    def __repr__(self) -> str:
        return f"Tunnel({self.id}, {self.host}:{self._port} -> 127.0.0.1:{self._local_port}, owner={self.owner})"


class TunnelManager:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._ids = count(1)
        self._tunnels: dict[TunnelId, TunnelImpl] = {}

    # --- opening and closing ----------------------------------------------------------------

    async def open(self, client: ClientState, host: HostId, port: int) -> TunnelImpl:
        if not _int(port) or not 1 <= port <= 65535:
            raise ValueError(f"port {port!r} is outside 1-65535")
        if client.closed:
            raise OSError("the Client has detached")
        if len(self.of(client)) >= MAX_TUNNELS:
            raise OSError(f"the Client already has {MAX_TUNNELS} Tunnels")
        with self.core.tracer.span("tunnel.open", **{"kelpye.host": str(host), "kelpye.port": port}):
            h = await self.core.hosts.get(host)
            tunnel = TunnelImpl(self, client, TunnelId(next(self._ids)), h, port, running())
            self._tunnels[tunnel.id] = tunnel
            if tunnel.owner_ is not None:
                tunnel.untrack = tunnel.owner_.track(lambda: self.close_now(tunnel))
            tunnel.watcher = self.core.spawn_detached(self._watch_host(tunnel), name=f"host watch of tunnel {tunnel.id}")
            client.output(TunnelListen(tunnel.id))
            try:
                async with asyncio.timeout(contract.TUNNEL_LISTEN_SECONDS):
                    local = await asyncio.shield(tunnel.listening)
            except TimeoutError:
                self.close_now(tunnel)
                raise OSError("the Client didn't start listening in time") from None
            except BaseException:
                self.close_now(tunnel)
                raise
            if local is None or tunnel.closed:
                self.close_now(tunnel)
                raise OSError("the Client couldn't listen")
            tunnel._local_port = local
            return tunnel

    def of(self, client: ClientState) -> list[TunnelImpl]:
        return [t for t in self._tunnels.values() if t.client is client]

    def close_now(self, tunnel: TunnelImpl) -> list[asyncio.Task[Any]]:
        """Stop the Tunnel and reset its connections; returns their tasks."""
        tasks = [c.task for c in tunnel.conns.values() if c.task is not None]
        if tunnel.closed:
            return tasks
        tunnel.closed = True
        self._tunnels.pop(tunnel.id, None)
        tunnel.untrack()
        if tunnel.watcher is not None and tunnel.watcher is not asyncio.current_task():
            tunnel.watcher.cancel()
        if not tunnel.listening.done():
            tunnel.listening.set_result(None)
        tunnel.client.output(TunnelStop(tunnel.id))
        for conn in list(tunnel.conns.values()):
            self._reset(conn, tell_client=False)  # the Client closes them with the Tunnel
        return tasks

    async def _watch_host(self, tunnel: TunnelImpl) -> None:
        await tunnel.host_.closed()
        self.close_now(tunnel)

    def detached(self, client: ClientState) -> None:
        for tunnel in self.of(client):
            self.close_now(tunnel)

    async def close(self) -> None:
        tasks = [t for tunnel in list(self._tunnels.values()) for t in self.close_now(tunnel)]
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- reports ------------------------------------------------------------------------------

    def report(self, client: ClientState, report: TunnelReport) -> None:
        """Handle a Tunnel report. One that names a Tunnel or connection this
        Client doesn't have is dropped; one that breaks the protocol for a
        connection resets it.
        """
        tunnel = self._tunnels.get(report.tunnel) if _int(report.tunnel) else None
        if tunnel is None or tunnel.client is not client or not _int(report.conn if not isinstance(
                report, TunnelListening) else 0):
            return
        if isinstance(report, TunnelListening):
            port = report.port
            if not tunnel.listening.done():
                tunnel.listening.set_result(port if _int(port) and 1 <= port <= 65535 else None)
            return
        if not tunnel.listening.done() or tunnel.listening.result() is None:
            return
        if isinstance(report, TunnelConnected):
            self._connected(tunnel, report.conn)
            return
        conn = tunnel.conns.get(report.conn)
        if conn is None or conn.done:
            return
        if isinstance(report, TunnelData):
            data = report.data
            if not isinstance(data, bytes) or len(data) > CHUNK_BYTES or conn.client_eof \
                    or conn.held + len(data) > contract.TUNNEL_WINDOW_BYTES:
                self._reset(conn)
                return
            conn.held += len(data)
            conn.received += len(data)
            conn.to_host += data
            conn.to_host_ready.set()
        elif isinstance(report, TunnelAck):
            n = report.bytes
            if not _int(n) or n == 0 or n > conn.unacked:
                self._reset(conn)
                return
            conn.unacked -= n
            conn.window.set()
        elif isinstance(report, TunnelClosed):
            if report.reset:
                self._reset(conn, tell_client=False)
            elif not conn.client_eof:
                conn.client_eof = True
                conn.to_host_ready.set()

    def _connected(self, tunnel: TunnelImpl, id: int) -> None:
        session = tunnel.client.session
        if id in tunnel.conns:
            self._reset(tunnel.conns[id])
            return
        if id <= tunnel.last_conn or sum(len(t.conns) for t in self.of(tunnel.client)) >= MAX_TUNNEL_CONNS:
            if session is not None:
                session.send_tunnel(tunnel.id, id, reset=True)
            tunnel.last_conn = max(tunnel.last_conn, id)
            return
        tunnel.last_conn = id
        conn = tunnel.conns[id] = _Conn(tunnel, id)
        conn.window.set()
        conn.task = self.core.spawn(self._serve(conn), owner=tunnel.owner_, name=f"tunnel {tunnel.id} conn {id}")

    # --- one connection -----------------------------------------------------------------------

    def _send(self, conn: _Conn, data: bytes = b"", *, eof: bool = False, reset: bool = False) -> None:
        session = conn.tunnel.client.session
        if session is not None:
            session.send_tunnel(conn.tunnel.id, conn.id, data, eof=eof, reset=reset)

    def _reset(self, conn: _Conn, *, tell_client: bool = True) -> None:
        """End the connection both ways at once, dropping what is held."""
        if conn.done:
            return
        conn.done = True
        conn.to_host.clear()
        conn.tunnel.conns.pop(conn.id, None)
        if tell_client:
            self._send(conn, reset=True)
        if conn.task is not None and conn.task is not asyncio.current_task():
            conn.task.cancel()

    def _finish(self, conn: _Conn) -> None:
        """Both sides have half-closed and everything was written."""
        if not conn.done:
            conn.done = True
            conn.tunnel.conns.pop(conn.id, None)

    async def _serve(self, conn: _Conn) -> None:
        tunnel = conn.tunnel
        attrs = {"kelpye.host": str(tunnel.host), "kelpye.port": tunnel.port}
        with self.core.tracer.span("tunnel.conn", **attrs) as span:
            try:
                try:
                    with self.core.tracer.span("tunnel.connect", **attrs):
                        async with asyncio.timeout(contract.TUNNEL_CONNECT_SECONDS):
                            conn.stream = await tunnel.host_.connect_tcp(tunnel.port)
                except (OSError, HostError, ValueError) as e:  # TimeoutError is an OSError
                    log.info("tunnel %s couldn't connect: %s", tunnel.id, type(e).__name__)
                    self._reset(conn)
                    return
                try:
                    async with asyncio.TaskGroup() as tg:
                        tg.create_task(self._host_to_client(conn))
                        tg.create_task(self._client_to_host(conn))
                    self._finish(conn)
                except* (OSError, HostError):
                    self._reset(conn)
            finally:
                span.set("bytes_sent", conn.sent)
                span.set("bytes_received", conn.received)
                if conn.stream is not None:
                    with contextlib.suppress(Exception):
                        await conn.stream.close()
                self._reset(conn, tell_client=False)

    async def _host_to_client(self, conn: _Conn) -> None:
        stream = conn.stream
        assert stream is not None
        window = contract.TUNNEL_WINDOW_BYTES
        while True:
            while conn.unacked >= window:
                conn.window.clear()
                await conn.window.wait()
            data = await stream.read(min(CHUNK_BYTES, window - conn.unacked))
            if conn.done:
                return
            if not data:
                conn.host_eof = True
                self._send(conn, eof=True)
                return
            conn.unacked += len(data)
            conn.sent += len(data)
            self._send(conn, data)

    async def _client_to_host(self, conn: _Conn) -> None:
        stream = conn.stream
        assert stream is not None
        while True:
            while not conn.to_host and not conn.client_eof:
                conn.to_host_ready.clear()
                await conn.to_host_ready.wait()
            if conn.to_host:
                data = bytes(conn.to_host)
                conn.to_host.clear()
                await stream.write(data)
                if conn.done:
                    return
                conn.held -= len(data)
                conn.tunnel.client.output(TunnelAck(conn.tunnel.id, conn.id, len(data)))
            elif conn.client_eof:
                await stream.close_write()
                return
