"""Tunnels (ui/client.py, runtime/command.py ``open_tunnel``): the test acts
as the Client, and a TCP server on 127.0.0.1 stands for the program on the
Host. Runs over the wire too (``KELPYE_WIRE=socket``).
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.hosts.host import HostUnavailable
from kelpye.interfaces.hosts.location import LOCAL, HostId
from kelpye.interfaces.runtime.command import CommandContext, Tunnel, command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.client import (
    CHUNK_BYTES,
    MAX_TUNNEL_CONNS,
    MAX_TUNNELS,
    TUNNEL_WINDOW_BYTES,
    TunnelAck,
    TunnelClosed,
    TunnelConnected,
    TunnelData,
    TunnelId,
    TunnelListen,
    TunnelListening,
    TunnelStop,
)
from tests.unit.implementations.core.presentation_helpers import Recorder, attach, client
from tests.unit.interfaces.harness import async_test, core

type Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def server(handler: Handler) -> AsyncIterator[int]:
    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    try:
        yield srv.sockets[0].getsockname()[1]
    finally:
        srv.close()
        srv.close_clients()


async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()
    writer.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def listen(d: Recorder, open: Awaitable[Tunnel], local_port: int | None = 4242) -> Tunnel:
    """Answer the ``TunnelListen`` that ``open`` causes, and return the Tunnel."""
    task = asyncio.ensure_future(open)
    seen = len(d.of(TunnelListen))
    await d.wait_for(lambda: len(d.of(TunnelListen)) > seen or task.done())
    if not task.done():
        await d.session.report(TunnelListening(d.of(TunnelListen)[-1].tunnel, local_port))
    return await task


async def opened(api: UserApi, d: Recorder, port: int) -> tuple[Tunnel, TunnelId]:
    ctx = api.active_client()
    assert ctx is not None
    t = await listen(d, ctx.open_tunnel(LOCAL, port))
    return t, d.of(TunnelListen)[-1].tunnel


def received(d: Recorder, tid: TunnelId, conn: int) -> bytes:
    return b"".join(m.data for m in d.log if isinstance(m, TunnelData) and (m.tunnel, m.conn) == (tid, conn))


def closes(d: Recorder, tid: TunnelId, conn: int) -> list[TunnelClosed]:
    return [m for m in d.log if isinstance(m, TunnelClosed) and (m.tunnel, m.conn) == (tid, conn)]


def acked(d: Recorder, tid: TunnelId, conn: int) -> int:
    return sum(m.bytes for m in d.log if isinstance(m, TunnelAck) and (m.tunnel, m.conn) == (tid, conn))


def tunnel_outputs(d: Recorder) -> list[Any]:
    return [m for m in d.log if isinstance(m, (TunnelData, TunnelClosed, TunnelAck, TunnelListen, TunnelStop))]


# --- opening ---------------------------------------------------------------------------------


@async_test
async def test_open_asks_the_client_to_listen_and_reports_its_port() -> None:
    async with client() as (api, d), server(echo) as port:
        t, tid = await opened(api, d, port)
        assert d.of(TunnelListen) == [TunnelListen(tid)]
        assert (t.local_port, t.host, t.port, t.owner) == (4242, LOCAL, port, "user")


@async_test
async def test_a_client_that_cannot_listen_or_does_not_answer_fails_the_open(monkeypatch: pytest.MonkeyPatch) -> None:
    async with client() as (api, d):
        ctx = api.active_client()
        assert ctx is not None
        with pytest.raises(OSError):
            await listen(d, ctx.open_tunnel(LOCAL, 8000), local_port=None)
        with pytest.raises(OSError):
            await listen(d, ctx.open_tunnel(LOCAL, 8000), local_port=0)
        monkeypatch.setattr(contract, "TUNNEL_LISTEN_SECONDS", 0.05)
        with pytest.raises(OSError):
            await ctx.open_tunnel(LOCAL, 8000)
        await d.wait_for(lambda: len(d.of(TunnelStop)) == 3)  # the Client stops each attempt


@async_test
async def test_bad_ports_unknown_hosts_and_too_many_tunnels_are_refused() -> None:
    async with client() as (api, d), server(echo) as port:
        ctx = api.active_client()
        assert ctx is not None
        for bad in (0, 70000, -1):
            with pytest.raises(ValueError):
                await ctx.open_tunnel(LOCAL, bad)
        with pytest.raises(HostUnavailable):
            await ctx.open_tunnel(HostId("nowhere"), port)
        for _ in range(MAX_TUNNELS):
            await opened(api, d, port)
        with pytest.raises(OSError):
            await ctx.open_tunnel(LOCAL, port)


@async_test
async def test_a_tunnel_records_the_owner_that_opened_it() -> None:
    async with client() as (api, d), server(echo) as port:
        ctx = api.active_client()
        assert ctx is not None
        with api.child("agent", label="Agent").acting():
            t = await listen(d, ctx.open_tunnel(LOCAL, port))
        assert t.owner == "user:agent"


# --- connections -----------------------------------------------------------------------------


@async_test
async def test_bytes_round_trip_and_are_acknowledged_once_written() -> None:
    async with client() as (api, d), server(echo) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"hello"))
        await d.wait_for(lambda: received(d, tid, 1) == b"hello" and acked(d, tid, 1) == 5)
        await d.session.report(TunnelAck(tid, 1, 5))
        await d.session.report(TunnelData(tid, 1, b" world"))
        await d.wait_for(lambda: received(d, tid, 1) == b"hello world" and acked(d, tid, 1) == 11)
        assert closes(d, tid, 1) == []


@async_test
async def test_half_close_works_both_ways() -> None:
    async def shout(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read()  # until the Client's half-close
        writer.write(b"got " + data)
        await writer.drain()
        writer.close()

    async with client() as (api, d), server(shout) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"abc"))
        await d.session.report(TunnelClosed(tid, 1))
        await d.wait_for(lambda: bool(closes(d, tid, 1)))
        assert received(d, tid, 1) == b"got abc"
        assert closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=False)]
        last_data = max(i for i, m in enumerate(d.log) if isinstance(m, TunnelData) and m.tunnel == tid)
        assert d.log.index(closes(d, tid, 1)[0]) > last_data


@async_test
async def test_a_refused_connection_is_reset() -> None:
    async with client() as (api, d):
        _, tid = await opened(api, d, free_port())
        await d.session.report(TunnelConnected(tid, 1))
        await d.wait_for(lambda: closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=True)])


@async_test
async def test_a_download_never_has_more_than_a_window_outstanding() -> None:
    size = 5 * 1024 * 1024

    async def big(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(bytes(size))
        await writer.drain()
        writer.close()

    async with client() as (api, d), server(big) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.wait_for(lambda: len(received(d, tid, 1)) == TUNNEL_WINDOW_BYTES)
        await asyncio.sleep(0.1)
        assert len(received(d, tid, 1)) == TUNNEL_WINDOW_BYTES  # waits for acks
        done = 0
        while not closes(d, tid, 1):
            got = len(received(d, tid, 1))
            assert got - done <= TUNNEL_WINDOW_BYTES
            if got > done:
                await d.session.report(TunnelAck(tid, 1, got - done))
                done = got
            await d.wait_for(lambda: len(received(d, tid, 1)) > done or bool(closes(d, tid, 1)))
        assert len(received(d, tid, 1)) == size
        assert closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=False)]


async def silent(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await asyncio.sleep(30)


@async_test
async def test_a_client_that_overruns_the_window_is_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contract, "TUNNEL_WINDOW_BYTES", 4)
    async with client() as (api, d), server(echo) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"12345"))
        await d.wait_for(lambda: closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=True)])


@async_test
async def test_a_chunk_over_chunk_bytes_resets_the_connection() -> None:
    async with client() as (api, d), server(silent) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, bytes(CHUNK_BYTES + 1)))
        await d.wait_for(lambda: closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=True)])


@async_test
async def test_an_ack_for_more_than_is_outstanding_resets_the_connection() -> None:
    async with client() as (api, d), server(silent) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelAck(tid, 1, 1))
        await d.wait_for(lambda: closes(d, tid, 1) == [TunnelClosed(tid, 1, reset=True)])


@pytest.mark.security
@async_test
async def test_reports_for_unknown_tunnels_or_connections_are_dropped() -> None:
    async with client() as (api, d), server(echo) as port:
        _, tid = await opened(api, d, port)
        before = tunnel_outputs(d)
        for report in (TunnelData(TunnelId(999), 1, b"x"), TunnelData(tid, 77, b"x"), TunnelAck(tid, 77, 1),
                       TunnelClosed(tid, 77, reset=True), TunnelConnected(TunnelId(999), 1),
                       TunnelListening(tid, 1)):
            await d.session.report(report)
        await d.refresh()
        assert tunnel_outputs(d) == before
        await d.session.report(TunnelConnected(tid, 1))  # still works
        await d.session.report(TunnelData(tid, 1, b"ok"))
        await d.wait_for(lambda: received(d, tid, 1) == b"ok")


@pytest.mark.security
@async_test
async def test_a_reused_connection_number_is_reset() -> None:
    async with client() as (api, d), server(echo) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 5))
        await d.session.report(TunnelConnected(tid, 5))
        await d.wait_for(lambda: closes(d, tid, 5) == [TunnelClosed(tid, 5, reset=True)])
        await d.session.report(TunnelConnected(tid, 3))  # lower than one already seen
        await d.wait_for(lambda: closes(d, tid, 3) == [TunnelClosed(tid, 3, reset=True)])


@pytest.mark.security
@async_test
async def test_connections_past_the_cap_are_reset() -> None:
    async with client() as (api, d), server(echo) as port:
        _, tid = await opened(api, d, port)
        for conn in range(1, MAX_TUNNEL_CONNS + 2):
            await d.session.report(TunnelConnected(tid, conn))
        await d.wait_for(lambda: bool(closes(d, tid, MAX_TUNNEL_CONNS + 1)))
        assert closes(d, tid, MAX_TUNNEL_CONNS + 1) == [TunnelClosed(tid, MAX_TUNNEL_CONNS + 1, reset=True)]
        assert all(closes(d, tid, c) == [] for c in range(1, MAX_TUNNEL_CONNS + 1))


# --- closing ---------------------------------------------------------------------------------


def eof_watcher(ended: asyncio.Event) -> Handler:
    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        ended.set()

    return handler


@async_test
async def test_close_stops_the_tunnel_and_its_connections() -> None:
    ended = asyncio.Event()
    async with client() as (api, d), server(eof_watcher(ended)) as port:
        t, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"x"))
        await d.wait_for(lambda: acked(d, tid, 1) == 1)
        await t.close()
        await asyncio.wait_for(ended.wait(), 5)
        await t.close()
        await d.wait_for(lambda: bool(d.of(TunnelStop)))
        await d.refresh()
        assert d.of(TunnelStop) == [TunnelStop(tid)]


@async_test
async def test_disabling_the_plugin_closes_its_tunnels() -> None:
    made: dict[str, Tunnel] = {}

    class P(Plugin):
        name: ClassVar[str] = "p"

        def activate(self, api: PluginApi) -> None:
            @command("p-open")
            async def p_open(ctx: CommandContext, port: int) -> None:
                made["t"] = await ctx.open_tunnel(LOCAL, port)

            api.register_command(p_open)

    async with core(lambda api: api.enable(P), attach=False) as (api, _), server(echo) as port:
        d = await attach(api)
        await listen(d, api.commands.run("p-open", port=port))
        tid = d.of(TunnelListen)[-1].tunnel
        assert made["t"].owner == "p"
        api.disable(P)
        await d.wait_for(lambda: TunnelStop(tid) in d.outputs)
        await d.close()


@async_test
async def test_detaching_closes_the_host_side_connections() -> None:
    ended = asyncio.Event()
    async with client() as (api, _), server(eof_watcher(ended)) as port:
        d = await attach(api)
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"x"))
        await d.wait_for(lambda: acked(d, tid, 1) == 1)
        await d.close()
        await asyncio.wait_for(ended.wait(), 5)
