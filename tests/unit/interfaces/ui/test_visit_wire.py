"""Visits over the Wire (ui/client.py ``serve``/``connect``,
proto/kelpye/v1/editor.proto rpc ``Visit``). Always served on a socket,
whatever ``KELPYE_WIRE`` says. Protocol errors ``connect`` never makes are
sent as raw frames.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from kelpye.interfaces.commands import visit_done
from kelpye.interfaces.core_settings import VISIT_KEYS
from kelpye.interfaces.runtime.events import CommandInvoked
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from kelpye.interfaces.ui.visit import Visit
from kelpye.v1 import editor_pb2 as pb
from tests.unit.interfaces.harness import async_test, file, logged
from tests.unit.interfaces.ui.test_agent_wire import frame, raw, served
from tests.unit.interfaces.ui.ui_helpers import until

pytestmark = pytest.mark.security


async def read_visit_reply(reader: asyncio.StreamReader) -> pb.VisitReply | None:
    n = 0
    for i in range(4):
        byte = await reader.read(1)
        if not byte:
            return None
        n |= (byte[0] & 0x7F) << (7 * i)
        if not byte[0] & 0x80:
            break
    return pb.VisitReply.FromString(await reader.readexactly(n))


@async_test
async def test_a_visit_through_connect_records_the_peer_and_waits(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    async with served() as (api, _, remote, d):
        assert d is not None
        api.values.set(VISIT_KEYS, {"C-c C-c": visit_done.name})
        visiting = await remote.visit(Visit(PROTOCOL_VERSION, str(tmp_path), ("a.txt",), wait=True))
        assert visiting.client == d.session.id
        args = dict([r for r in logged(api, CommandInvoked) if r.event.command == "files-visit"][-1].event.args)
        assert f"pid {os.getpid()}" in args["origin"]
        await d.press("C-c C-c")
        assert await asyncio.wait_for(visiting.wait(), 5) is True


@async_test
async def test_a_message_after_the_visit_is_a_protocol_error(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    async with served() as (api, server, _, d):
        assert d is not None
        reader, writer = await raw(server)
        visit = pb.Visit(protocol_version=PROTOCOL_VERSION, cwd=str(tmp_path), files=["a.txt"], wait=True)
        writer.write(frame(pb.Opening(visit=visit)))
        await writer.drain()
        first = await read_visit_reply(reader)
        assert first is not None and first.WhichOneof("msg") == "visited"
        writer.write(frame(pb.Opening(visit=visit)))
        await writer.drain()
        second = await read_visit_reply(reader)
        assert second is not None and second.WhichOneof("msg") == "exit" and second.exit.error
        b = next(b for b in api.buffers.all() if b.name == "a.txt")
        await until(lambda: not api.visit_waiting(b))
        writer.close()


@async_test
async def test_a_visit_with_no_window_attached_is_answered_without_a_client(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    async with served(attach=False) as (_, _, remote, _):
        visiting = await remote.visit(Visit(PROTOCOL_VERSION, str(tmp_path), ("a.txt",), wait=True))
        assert visiting.client is None
