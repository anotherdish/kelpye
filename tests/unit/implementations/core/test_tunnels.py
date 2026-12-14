"""Tunnels, core side (implementations/core/tunnels.py, session.py
``send_tunnel``, hosts.py ``connect_tcp``).
"""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import pytest

from kelpye.implementations.core.core import Core
from kelpye.implementations.core.hosts import LocalHost
from kelpye.interfaces.hosts.host import HostUnavailable
from kelpye.interfaces.hosts.location import LOCAL
from kelpye.interfaces.ui.client import (
    CHUNK_BYTES,
    MAX_PENDING_OUTPUTS,
    TunnelAck,
    TunnelClosed,
    TunnelConnected,
    TunnelData,
    TunnelId,
    TunnelListen,
    TunnelStop,
    start_core,
)
from tests.unit.implementations.core.presentation_helpers import client
from tests.unit.interfaces.harness import HELLO, async_test
from tests.unit.interfaces.ui.test_tunnels import echo, opened, server


async def outputs_until(session: Any, done: Any) -> list[Any]:
    out: list[Any] = []
    async for m in session.output():
        out.append(m)
        if done(m):
            return out
    return out


@async_test
async def test_a_connection_is_one_bulk_entry_with_its_close_after_its_data() -> None:
    core = await start_core(config_dir=None, init=lambda api: None)
    try:
        session = await core.attach(HELLO)
        tid = TunnelId(1)
        for _ in range(MAX_PENDING_OUTPUTS + 10):  # many small reads, one entry
            session.send_tunnel(tid, 1, b"ab")  # type: ignore[attr-defined]
        session.send_tunnel(tid, 1, bytes(CHUNK_BYTES), eof=True)  # type: ignore[attr-defined]
        session.send_tunnel(tid, 1, b"after eof")  # type: ignore[attr-defined]
        out = await outputs_until(session, lambda m: isinstance(m, TunnelClosed))
        data = [m for m in out if isinstance(m, TunnelData)]
        assert all(len(m.data) <= CHUNK_BYTES for m in data)
        assert b"".join(m.data for m in data) == b"ab" * (MAX_PENDING_OUTPUTS + 10) + bytes(CHUNK_BYTES)
        assert out[-1] == TunnelClosed(tid, 1, reset=False)
        await session.close()
    finally:
        await core.close()


@async_test
async def test_a_reset_drops_what_is_waiting() -> None:
    core = await start_core(config_dir=None, init=lambda api: None)
    try:
        session = await core.attach(HELLO)
        tid = TunnelId(1)
        session.send_tunnel(tid, 1, b"x" * 100)  # type: ignore[attr-defined]
        session.send_tunnel(tid, 1, reset=True)  # type: ignore[attr-defined]
        out = await outputs_until(session, lambda m: isinstance(m, TunnelClosed))
        assert not any(isinstance(m, TunnelData) for m in out)
        assert out[-1] == TunnelClosed(tid, 1, reset=True)
        await session.close()
    finally:
        await core.close()


@async_test
async def test_the_host_closing_closes_the_tunnel() -> None:
    ended = asyncio.Event()

    async def watcher(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        ended.set()

    async with client() as (api, d), server(watcher) as port:
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        core: Core = api.core
        await d.session.report(TunnelData(tid, 1, b"x"))
        await d.wait_for(lambda: bool(d.of(TunnelAck)))  # connected and written
        host = await core.hosts.get(LOCAL)
        await host.close()
        await asyncio.wait_for(ended.wait(), 5)
        await d.wait_for(lambda: TunnelStop(tid) in d.outputs)


@async_test
async def test_spans_name_the_host_and_port_and_count_bytes() -> None:
    async with client() as (api, d), server(echo) as port:
        api.profile.start()
        _, tid = await opened(api, d, port)
        await d.session.report(TunnelConnected(tid, 1))
        await d.session.report(TunnelData(tid, 1, b"secret"))
        await d.wait_for(lambda: any(isinstance(m, TunnelData) for m in d.outputs))
        await d.session.report(TunnelClosed(tid, 1))
        await d.wait_for(lambda: any(isinstance(m, TunnelClosed) for m in d.outputs))
        await asyncio.sleep(0.05)
        records = [r for root in api.profile.turns(limit=10**6) for r in api.profile.tree(root.id)]
        by_name = {r.name: dict(r.attrs) for r in records if r.name.startswith("tunnel.")}
        assert set(by_name) == {"tunnel.open", "tunnel.conn", "tunnel.connect"}
        assert by_name["tunnel.open"] == {"kelpye.host": "local", "kelpye.port": port}
        assert by_name["tunnel.conn"]["bytes_received"] == 6 and by_name["tunnel.conn"]["bytes_sent"] == 6
        assert not any("secret" in str(v) for attrs in by_name.values() for v in attrs.values())
        assert d.of(TunnelListen)


# --- LocalHost ---------------------------------------------------------------------------------


def _has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@async_test
async def test_connect_tcp_falls_back_to_ipv6_loopback() -> None:
    if not _has_ipv6():
        pytest.skip("no IPv6 loopback")
    core = Core(config_dir=None)
    srv = await asyncio.start_server(echo, "::1", 0)
    try:
        port = srv.sockets[0].getsockname()[1]
        host = LocalHost(core)
        stream = await host.connect_tcp(port)
        await stream.write(b"hi")
        assert await stream.read(10) == b"hi"
        await host.close()
    finally:
        srv.close()


@async_test
async def test_close_write_half_closes_and_host_close_closes_streams() -> None:
    core = Core(config_dir=None)
    got: list[bytes] = []

    async def collect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        got.append(await reader.read())  # until the half-close
        writer.write(b"bye")
        await writer.drain()
        await asyncio.sleep(10)

    srv = await asyncio.start_server(collect, "127.0.0.1", 0)
    try:
        host = LocalHost(core)
        stream = await host.connect_tcp(srv.sockets[0].getsockname()[1])
        await stream.write(b"abc")
        await stream.close_write()
        await stream.close_write()
        assert await stream.read(10) == b"bye"  # reading still works
        assert got == [b"abc"]
        await host.close()
        assert host._streams == set()
        with pytest.raises(HostUnavailable):
            await host.connect_tcp(1)
    finally:
        srv.close()
