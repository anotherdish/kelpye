"""Agent Sessions over the Wire (ui/client.py ``serve``/``connect``,
proto/kelpye/v1/editor.proto rpc ``Agent``). Always served on a socket,
whatever ``KELPYE_WIRE`` says.

Protocol errors that ``connect`` never makes are sent as raw frames, written
with the framing proto/kelpye/v1/editor.proto documents (a varint length of at
most 4 bytes, then the message).
"""

from __future__ import annotations

import asyncio
import re
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from google.protobuf.message import Message

from kelpye.interfaces.runtime.agent import tool_spec
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import AgentChannel, AgentRefused, ToolResult
from kelpye.interfaces.ui.client import MAX_MESSAGE_BYTES, PROTOCOL_VERSION, Core, Server, connect, serve, start_core
from kelpye.v1 import editor_pb2 as pb
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    Driver,
    EchoTool,
    HELLO,
    allow_agents,
    approve,
    asked,
    async_test,
    tooled,
)
from tests.unit.interfaces.ui.ui_helpers import client, until

pytestmark = pytest.mark.security


@asynccontextmanager
async def served(*, attach: bool = True) -> AsyncIterator[tuple[UserApi, Server, Core, Driver | None]]:
    """A core served on a socket, reached with ``connect``, and one Client
    attached through it unless ``attach`` is False.
    """
    holder: dict[str, UserApi] = {}

    def init(api: UserApi) -> None:
        holder["api"] = api
        tooled(api)
        allow_agents(api)

    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    c = await start_core(config_dir=None, init=init)
    try:
        server = await serve(c, directory / "core.sock")
        remote = await connect(server.socket)
        driver = Driver(await remote.attach(HELLO)) if attach else None
        try:
            yield holder["api"], server, remote, driver
        finally:
            if driver is not None:
                await driver.close()
            await remote.close()
            await server.close()
    finally:
        await c.close()
        shutil.rmtree(directory, ignore_errors=True)


async def attached(api: UserApi, remote: Core, d: Driver | None) -> AgentChannel:
    assert d is not None
    attach = asyncio.create_task(remote.attach_agent(AGENT_HELLO))
    await asked(api, attach)
    await approve(d)
    return await asyncio.wait_for(attach, 5)


# --- through connect ----------------------------------------------------------------


@async_test
async def test_an_agent_attaches_over_the_socket() -> None:
    async with served() as (api, _, remote, d):
        channel = await attached(api, remote, d)
        assert re.fullmatch(r"agent:test-agent#\d+", channel.label)


@async_test
async def test_the_tool_list_crosses_the_socket_unchanged() -> None:
    async with served() as (api, _, remote, d):
        channel = await attached(api, remote, d)
        assert list(channel.tools()) == [tool_spec(EchoTool)]


@async_test
async def test_a_call_and_its_result_cross_the_socket() -> None:
    async with served() as (api, _, remote, d):
        channel = await attached(api, remote, d)
        assert await channel.call("agent-t-echo", {"text": "héllo"}) == ToolResult.json({"text": "héllo"})


@async_test
async def test_a_refusal_before_welcome_raises_agent_refused_through_connect() -> None:
    async with served(attach=False) as (_, _, remote, _):
        with pytest.raises(AgentRefused):
            await asyncio.wait_for(remote.attach_agent(AGENT_HELLO), 5)


@async_test
async def test_the_user_saying_no_raises_agent_refused_through_connect() -> None:
    async with served() as (api, _, remote, d):
        assert d is not None
        attach = asyncio.create_task(remote.attach_agent(AGENT_HELLO))
        await asked(api, attach)
        await d.press("C-g")
        with pytest.raises(AgentRefused):
            await asyncio.wait_for(attach, 5)


@async_test
async def test_closing_the_agent_connection_withdraws_the_prompt() -> None:
    async with served() as (api, _, remote, d):
        attach = asyncio.create_task(remote.attach_agent(AGENT_HELLO))
        await asked(api, attach)
        attach.cancel()
        await until(lambda: client(api).prompt.active is None)


# --- raw frames ------------------------------------------------------------------------


def frame(msg: Message) -> bytes:
    body = msg.SerializeToString()
    n, prefix = len(body), bytearray()
    while True:
        byte, n = n & 0x7F, n >> 7
        prefix.append(byte | 0x80 if n else byte)
        if not n:
            return bytes(prefix) + body


async def read_reply(reader: asyncio.StreamReader) -> pb.AgentReply | None:
    n = 0
    for i in range(4):
        byte = await reader.read(1)
        if not byte:
            return None
        n |= (byte[0] & 0x7F) << (7 * i)
        if not byte[0] & 0x80:
            break
    assert n <= MAX_MESSAGE_BYTES
    return pb.AgentReply.FromString(await reader.readexactly(n))


async def exit_of(reader: asyncio.StreamReader) -> pb.Exit | None:
    """Read to the end of the stream; the Exit seen, if any."""
    exit = None
    try:
        while (reply := await read_reply(reader)) is not None:
            if reply.WhichOneof("msg") == "exit":
                exit = reply.exit
    except (ConnectionResetError, asyncio.IncompleteReadError):
        pass
    return exit


def agent_hello() -> bytes:
    return frame(pb.AgentMsg(hello=pb.AgentHello(protocol_version=PROTOCOL_VERSION, name="raw", version="1")))


async def raw(server: Server) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_unix_connection(str(server.socket))


@async_test
async def test_a_second_agent_hello_is_a_protocol_error() -> None:
    async with served() as (api, server, _, _):
        reader, writer = await raw(server)
        writer.write(agent_hello())
        await writer.drain()
        await until(lambda: client(api).prompt.active is not None)
        writer.write(agent_hello())
        await writer.drain()
        exit = await asyncio.wait_for(exit_of(reader), 5)
        writer.close()
        assert exit is not None and exit.error


@async_test
async def test_a_call_before_welcome_is_a_protocol_error() -> None:
    async with served() as (api, server, _, _):
        reader, writer = await raw(server)
        writer.write(agent_hello())
        await writer.drain()
        await until(lambda: client(api).prompt.active is not None)
        writer.write(frame(pb.AgentMsg(call=pb.ToolCall(request=1, tool="agent-t-echo", args_json="{}"))))
        await writer.drain()
        exit = await asyncio.wait_for(exit_of(reader), 5)
        writer.close()
        assert exit is not None and exit.error


@async_test
async def test_a_protocol_error_while_asking_withdraws_the_prompt() -> None:
    async with served() as (api, server, _, _):
        reader, writer = await raw(server)
        writer.write(agent_hello())
        await writer.drain()
        await until(lambda: client(api).prompt.active is not None)
        writer.write(agent_hello())
        await writer.drain()
        await asyncio.wait_for(exit_of(reader), 5)
        writer.close()
        await until(lambda: client(api).prompt.active is None)
