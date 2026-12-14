"""An Agent Session over a real Unix socket, against a fake Core, so the
wire's own rules are checked apart from the core's (implementations/wire/
agent.py, server.py and client.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from kelpye.implementations.wire.framing import frame, read_message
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
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Exit, Hello, connect, serve
from kelpye.v1 import editor_pb2 as pb
from tests.unit.interfaces.harness import async_test

pytestmark = pytest.mark.security

HELLO = AgentHello(PROTOCOL_VERSION, "bot", "1")
ECHO = ToolSpec("echo", "Echo.", {"type": "object", "properties": {}, "additionalProperties": False})


class FakeChannel:
    def __init__(self) -> None:
        self.label = "agent:bot#1"
        self.specs: tuple[ToolSpec, ...] = (ECHO,)
        self.queue: asyncio.Queue[AgentUpdate | None] = asyncio.Queue()
        self.gate = asyncio.Event()
        self.cancelled = 0
        self.closed = asyncio.Event()

    def tools(self) -> Sequence[ToolSpec]:
        return self.specs

    async def call(self, tool: str, args: JsonObject) -> ToolResult:
        if tool == "slow":
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        return ToolResult.json({"tool": tool, "args": dict(args)})

    async def updates(self) -> AsyncIterator[AgentUpdate]:
        while (u := await self.queue.get()) is not None:
            yield u

    async def close(self) -> None:
        self.closed.set()
        self.queue.put_nowait(None)


class FakeCore:
    def __init__(self) -> None:
        self.channel = FakeChannel()
        self.answer: asyncio.Future[bool] | None = None
        self.asking = asyncio.Event()
        self.withdrawn = asyncio.Event()
        self.peer: Peer | None = None

    async def attach(self, hello: Hello) -> Any:
        raise RuntimeError("no Clients here")

    async def attach_agent(self, hello: AgentHello, *, peer: Peer | None = None) -> FakeChannel:
        self.peer = peer
        self.answer = asyncio.get_running_loop().create_future()
        self.asking.set()
        try:
            yes = await self.answer
        except asyncio.CancelledError:
            self.withdrawn.set()
            raise
        if not yes:
            raise AgentRefused("the user said no")
        return self.channel

    def approve(self, yes: bool = True) -> None:
        assert self.answer is not None
        self.answer.set_result(yes)

    async def close(self) -> None:
        pass


@asynccontextmanager
async def served() -> AsyncIterator[tuple[FakeCore, Path]]:
    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = FakeCore()
    server = await serve(core, d / "core.sock")  # type: ignore[arg-type]
    try:
        yield core, server.socket
    finally:
        await server.close()
        shutil.rmtree(d, ignore_errors=True)


async def approved(core: FakeCore, socket: Path) -> Any:
    attach = asyncio.create_task((await connect(socket)).attach_agent(HELLO))
    await asyncio.wait_for(core.asking.wait(), 5)
    core.approve()
    return await asyncio.wait_for(attach, 5)


# --- through connect ---------------------------------------------------------------------


@async_test
async def test_an_approved_agent_calls_tools_and_the_core_learns_its_peer() -> None:
    async with served() as (core, socket):
        channel = await approved(core, socket)
        assert channel.label == "agent:bot#1" and list(channel.tools()) == [ECHO]
        assert await channel.call("echo", {"x": [1, "é"]}) == ToolResult.json({"tool": "echo", "args": {"x": [1, "é"]}})
        assert core.peer is not None and core.peer.pid == os.getpid()
        await channel.close()
        await asyncio.wait_for(core.channel.closed.wait(), 5)


@async_test
async def test_a_refusal_raises_agent_refused_with_its_reason() -> None:
    async with served() as (core, socket):
        attach = asyncio.create_task((await connect(socket)).attach_agent(HELLO))
        await asyncio.wait_for(core.asking.wait(), 5)
        core.approve(False)
        with pytest.raises(AgentRefused, match="the user said no"):
            await asyncio.wait_for(attach, 5)


@async_test
async def test_cancelling_the_attach_withdraws_it() -> None:
    async with served() as (core, socket):
        attach = asyncio.create_task((await connect(socket)).attach_agent(HELLO))
        await asyncio.wait_for(core.asking.wait(), 5)
        attach.cancel()
        await asyncio.wait_for(core.withdrawn.wait(), 5)


@async_test
async def test_concurrent_calls_and_cancelling_one() -> None:
    async with served() as (core, socket):
        channel = await approved(core, socket)
        slow = asyncio.create_task(channel.call("slow", {}))
        await asyncio.sleep(0.05)
        assert await channel.call("echo", {}) == ToolResult.json({"tool": "echo", "args": {}})
        slow.cancel()
        await asyncio.sleep(0.05)
        assert core.channel.cancelled == 1
        assert await channel.call("echo", {}) == ToolResult.json({"tool": "echo", "args": {}})


@async_test
async def test_updates_are_forwarded_and_exit_ends_the_channel() -> None:
    async with served() as (core, socket):
        channel = await approved(core, socket)
        updates = channel.updates()
        changed = ToolsChanged((ECHO, ToolSpec("more", "", ECHO.input_schema)))
        core.channel.queue.put_nowait(changed)
        assert await asyncio.wait_for(anext(updates), 5) == changed
        assert list(channel.tools()) == list(changed.tools)
        core.channel.queue.put_nowait(Exit("stopped by the user"))
        assert await asyncio.wait_for(anext(updates), 5) == Exit("stopped by the user")
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(anext(updates), 5)
        with pytest.raises(RuntimeError):
            await channel.call("echo", {})


# --- raw frames --------------------------------------------------------------------------


def agent_hello() -> bytes:
    return frame(pb.AgentMsg(hello=pb.AgentHello(protocol_version=PROTOCOL_VERSION, name="raw")))


def call(request: int, args_json: str = "{}", tool: str = "echo") -> bytes:
    return frame(pb.AgentMsg(call=pb.ToolCall(request=request, tool=tool, args_json=args_json)))


async def raw(core: FakeCore, socket: Path, *, approve: bool = True) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_unix_connection(str(socket))
    writer.write(agent_hello())
    await asyncio.wait_for(core.asking.wait(), 5)
    if approve:
        core.approve()
        reply = await asyncio.wait_for(read_message(reader, pb.AgentReply), 5)
        assert reply is not None and reply.WhichOneof("msg") == "welcome"
    return reader, writer


async def replies(reader: asyncio.StreamReader) -> list[pb.AgentReply]:
    out = []
    try:
        while (r := await asyncio.wait_for(read_message(reader, pb.AgentReply), 5)) is not None:
            out.append(r)
    except ConnectionResetError:
        pass
    return out


def is_error_exit(rs: list[pb.AgentReply]) -> bool:
    return bool(rs) and rs[-1].WhichOneof("msg") == "exit" and rs[-1].exit.error


@pytest.mark.parametrize("early", [agent_hello(), call(1)])
@async_test
async def test_a_message_before_welcome_is_an_error_and_withdraws_the_attach(early: bytes) -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket, approve=False)
        writer.write(early)
        assert is_error_exit(await replies(reader))
        await asyncio.wait_for(core.withdrawn.wait(), 5)
        writer.close()


@async_test
async def test_closing_while_asked_withdraws_the_attach() -> None:
    async with served() as (core, socket):
        _, writer = await raw(core, socket, approve=False)
        writer.close()
        await asyncio.wait_for(core.withdrawn.wait(), 5)


@pytest.mark.parametrize("args_json", ["[]", "1", "{", "NaN", '{"a": NaN}', "[" * 10_000])
@async_test
async def test_arguments_that_arent_a_json_object_get_an_error_result(args_json: str) -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket)
        writer.write(call(7, args_json))
        reply = await asyncio.wait_for(read_message(reader, pb.AgentReply), 5)
        assert reply is not None and reply.result.request == 7 and reply.result.is_error
        writer.close()


@async_test
async def test_a_cancelled_call_gets_exactly_one_error_result() -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket)
        writer.write(call(1, tool="slow") + frame(pb.AgentMsg(cancel=pb.CancelCall(request=1))))
        writer.write(frame(pb.AgentMsg(cancel=pb.CancelCall(request=99))))  # unknown: ignored
        reply = await asyncio.wait_for(read_message(reader, pb.AgentReply), 5)
        assert reply is not None and reply.result.request == 1 and reply.result.is_error
        writer.write(call(1))  # the number is free again
        reply = await asyncio.wait_for(read_message(reader, pb.AgentReply), 5)
        assert reply is not None and json.loads(reply.result.content[0].text)["tool"] == "echo"
        writer.write_eof()
        assert await replies(reader) == []
        await asyncio.wait_for(core.channel.closed.wait(), 5)


@async_test
async def test_a_duplicate_unfinished_request_is_a_protocol_error() -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket)
        writer.write(call(1, tool="slow") + call(1, tool="slow"))
        assert is_error_exit(await replies(reader))
        await asyncio.wait_for(core.channel.closed.wait(), 5)
        writer.close()


@async_test
async def test_too_many_unfinished_calls_is_a_protocol_error() -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket)
        writer.write(b"".join(call(n, tool="slow") for n in range(MAX_PENDING_CALLS + 1)))
        assert is_error_exit(await replies(reader))
        writer.close()


@async_test
async def test_a_second_agent_hello_after_welcome_is_a_protocol_error() -> None:
    async with served() as (core, socket):
        reader, writer = await raw(core, socket)
        writer.write(agent_hello())
        assert is_error_exit(await replies(reader))
        writer.close()
