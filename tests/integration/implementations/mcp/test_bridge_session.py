"""The MCP Bridge between an MCP client and a real core served on a Unix
socket: the bridge runs in process over the SDK's memory streams, and the
user approves through a Client as in the harness.
"""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

import asyncio
import contextlib
import json
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

import anyio
import mcp_types as types
from mcp.client.session import ClientSession, IncomingMessage
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams

from kelpye.implementations.mcp.bridge import WAITING, Ended, serve
from kelpye.interfaces.runtime.agent import AgentAttached, AgentDetached, AgentTool, DetachReason, ToolContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import JsonObject, ToolResult
from kelpye.interfaces.ui.client import Core, connect, start_core
from kelpye.interfaces.ui.client import serve as serve_core
from kelpye.interfaces.commands import session_stop
from tests.unit.interfaces.harness import (
    APPROVAL_DELAY,
    HELLO,
    Driver,
    allow_agents,
    approve,
    async_test,
    logged,
    tooled,
)

SLOW: list[str] = []


class SlowTool(AgentTool):
    name: ClassVar[str] = "agent-t-slow"
    description: ClassVar[str] = "Wait forever."
    input_schema: ClassVar[JsonObject] = {"type": "object", "properties": {}, "additionalProperties": False}
    targets: ClassVar[bool] = False

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        SLOW.append("started")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            SLOW.append("cancelled")
            raise
        return ToolResult.text("never")


@dataclass
class Kelpye:
    core: Core
    api: UserApi
    driver: Driver
    socket: Path


@asynccontextmanager
async def kelpye() -> AsyncIterator[Kelpye]:
    apis: list[UserApi] = []

    async def init(api: UserApi) -> None:
        apis.append(api)
        tooled(api)
        allow_agents(api)
        api.register_extension(SlowTool)

    core = await start_core(config_dir=None, init=init)
    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))  # short, for sun_path
    try:
        server = await serve_core(core, directory / "core.sock")
        remote = await connect(server.socket)
        driver = Driver(await remote.attach(HELLO))
        try:
            yield Kelpye(core, apis[0], driver, server.socket)
        finally:
            await driver.close()
            await remote.close()
            await server.close()
    finally:
        await core.close()
        shutil.rmtree(directory, ignore_errors=True)


@dataclass
class Bridged:
    session: ClientSession
    bridge: asyncio.Task[Ended | None]
    changes: list[types.ToolListChangedNotification] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    async def on_message(self, message: IncomingMessage) -> None:
        if isinstance(message, types.ToolListChangedNotification):
            self.changes.append(message)
            self.changed.set()


@asynccontextmanager
async def bridged(socket: Path, name: str = "my host/é") -> AsyncIterator[Bridged]:
    """An initialized MCP client session to a bridge for ``socket``. On
    exit the client closes the bridge's stdin.
    """
    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        b = Bridged(None, asyncio.create_task(serve(socket, s_read, s_write)))  # type: ignore[arg-type]
        info = types.Implementation(name=name, version="1.0")
        async with ClientSession(c_read, c_write, message_handler=b.on_message, client_info=info) as session:
            b.session = session
            init = await session.initialize()
            assert init.capabilities.tools is not None and init.capabilities.tools.list_changed
            yield b
        await c_write.aclose()


async def until_asked(api: UserApi) -> None:
    async def poll() -> None:
        while (c := api.active_client()) is None or c.prompt.active is None:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), 5)


def text(result: types.CallToolResult) -> str:
    [content] = result.content
    assert isinstance(content, types.TextContent)
    return content.text


@async_test
async def test_tools_appear_on_approval_and_calls_reach_the_core() -> None:
    async with kelpye() as p, bridged(p.socket) as b:
        assert (await b.session.list_tools()).tools == []
        waiting = await b.session.call_tool("agent-t-echo", {"text": "x"})
        assert waiting.is_error and text(waiting) == WAITING

        await until_asked(p.api)
        await approve(p.driver)
        await asyncio.wait_for(b.changed.wait(), 5)

        tools = {t.name: t for t in (await b.session.list_tools()).tools}
        assert set(tools) == {"agent-t-echo", "agent-t-slow"}
        echo = tools["agent-t-echo"]
        assert echo.annotations is not None and echo.annotations.read_only_hint is True
        assert echo.input_schema["properties"]["text"] == {"type": "string"}

        result = await b.session.call_tool("agent-t-echo", {"text": "héllo"})
        assert not result.is_error and json.loads(text(result)) == {"text": "héllo"}
        bad = await b.session.call_tool("agent-t-echo", {"nope": 1})
        assert bad.is_error

        [attached] = logged(p.api, AgentAttached)
        assert "my host--" in attached.event.label
    ended = await asyncio.wait_for(b.bridge, 5)
    assert ended is None
    detached = [r.event for r in logged(p.api, AgentDetached)]
    assert [e.reason for e in detached] == [DetachReason.DISCONNECTED]


@async_test
async def test_cancelling_an_mcp_request_cancels_the_tool_call() -> None:
    SLOW.clear()
    async with kelpye() as p, bridged(p.socket) as b:
        await b.session.list_tools()
        await until_asked(p.api)
        await approve(p.driver)
        await asyncio.wait_for(b.changed.wait(), 5)
        with anyio.move_on_after(0.5):
            await b.session.call_tool("agent-t-slow", {})
        for _ in range(500):
            if SLOW == ["started", "cancelled"]:
                break
            await asyncio.sleep(0.01)
        assert SLOW == ["started", "cancelled"]
        result = await b.session.call_tool("agent-t-echo", {})
        assert not result.is_error


@async_test
async def test_a_refused_attach_ends_the_bridge_with_the_reason() -> None:
    async with kelpye() as p, bridged(p.socket) as b:
        await b.session.list_tools()
        await until_asked(p.api)
        await asyncio.sleep(APPROVAL_DELAY)
        await p.driver.press("RET")  # "no" is selected first
        ended = await asyncio.wait_for(b.bridge, 5)
        assert ended is not None and ended.error and ended.reason.startswith("kelpye refused the attach")
        assert b.changes == []


@async_test
async def test_an_unreachable_core_ends_the_bridge() -> None:
    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    try:
        async with bridged(directory / "core.sock") as b:
            with contextlib.suppress(MCPError):  # the bridge may end before it answers
                await b.session.list_tools()
            ended = await asyncio.wait_for(b.bridge, 5)
            assert ended is not None and ended.error and "can't attach to kelpye" in ended.reason
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@async_test
async def test_agent_stop_ends_the_bridge() -> None:
    async with kelpye() as p, bridged(p.socket) as b:
        await b.session.list_tools()
        await until_asked(p.api)
        await approve(p.driver)
        await asyncio.wait_for(b.changed.wait(), 5)
        stop = asyncio.create_task(p.api.commands.run(session_stop))
        await asyncio.sleep(0.05)
        if not stop.done():
            await p.driver.press("RET")  # the only session
        await asyncio.wait_for(stop, 5)
        ended = await asyncio.wait_for(b.bridge, 5)
        assert ended is not None and ended.reason.startswith("kelpye ended the session")
