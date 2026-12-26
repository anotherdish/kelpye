"""The MCP Bridge: a stdio MCP server that relays an agent host's tool
lists and calls to an Agent Session (the Flow in ``interfaces/ui/agent.py``).

The attach starts with the host's first tools request, when MCP
``clientInfo`` is known in both protocol eras: after ``initialize`` in the
handshake era, and in every request's envelope in the 2026-07-28 era. Hosts
list tools right after connecting. Tool list changes go out both as
``notifications/tools/list_changed`` (handshake era) and to
``subscriptions/listen`` streams (2026-07-28 era).

Started by an agent kelpye launched, the bridge carries its launch token
(``ui/agent.py`` ``TOKEN_ENV``, taken out of the environment by
``kelpye mcp``) in ``AgentHello``, so it binds without asking. Nobody has to
approve it, so its first request waits for that instead of listing no tools:
some hosts, such as Codex, ignore tool list changes.

A refused or failed attach, or an ``Exit``, ends the bridge (``Ended``):
until approval the tool list is empty, so an error result would never
reach the agent, while a host shows an ended server as failed and can
restart it to ask again.
"""

from __future__ import annotations

import base64
import importlib.metadata
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import anyio.abc
import mcp_types as types
from mcp.server import NotificationOptions, Server, ServerRequestContext
from mcp.server.session import ServerSession
from mcp.server.stdio import stdio_server
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler
from mcp.shared.subscriptions import ToolsListChanged

from kelpye.interfaces.ui.agent import (
    AgentChannel,
    AgentHello,
    AgentRefused,
    Audience,
    ImageContent,
    ToolResult,
    ToolsChanged,
    ToolSpec,
)
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, connect

WAITING = "waiting for approval in kelpye"
INSTRUCTIONS = "kelpye's tools appear once the user approves this agent in kelpye."
MAX_LISTENERS = 4
ATTACH_SECONDS = 8.0
"""How long a launched agent's request waits to be attached; Codex gives a server 10 seconds to start."""

_NOT_NAME = re.compile(r"[^A-Za-z0-9 ._-]")


@dataclass(frozen=True, slots=True)
class Ended:
    """Why the bridge ended other than by stdin closing. ``error`` makes
    the exit status non-zero.
    """

    reason: str
    error: bool = True


def agent_name(name: str) -> str:
    """``name`` made a valid ``AgentHello.name``: other characters become
    ``-``, leading separators go, and it is cut to 32; "agent" if nothing is left.
    """
    return _NOT_NAME.sub("-", name).lstrip(" ._-")[:32] or "agent"


def agent_version(version: str) -> str:
    """``version`` made a valid ``AgentHello.version``."""
    return "".join(c if " " <= c <= "~" else "-" for c in version)[:64]


def hello_from(info: types.Implementation | None, token: bytes | None = None) -> AgentHello:
    if info is None:
        return AgentHello(PROTOCOL_VERSION, "agent", token=token)
    return AgentHello(PROTOCOL_VERSION, agent_name(info.name), agent_version(info.version), token)


def to_tool(spec: ToolSpec) -> types.Tool:
    return types.Tool(
        name=spec.name,
        description=spec.description,
        input_schema=dict(spec.input_schema),
        annotations=types.ToolAnnotations(read_only_hint=spec.read_only),
        _meta={"ui": {"visibility": ["app"]}} if spec.audience is Audience.HARNESS else None,
    )


def to_result(result: ToolResult) -> types.CallToolResult:
    content: list[types.ContentBlock] = [
        types.ImageContent(data=base64.b64encode(c.data).decode("ascii"), mime_type=c.media_type)
        if isinstance(c, ImageContent)
        else types.TextContent(text=c.text)
        for c in result.content
    ]
    return types.CallToolResult(content=content, is_error=result.is_error)


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=True)


class _Bridge:
    def __init__(self, socket: Path, tasks: anyio.abc.TaskGroup, token: bytes | None) -> None:
        self._socket = socket
        self._token = token
        self._tasks = tasks
        self._session: ServerSession | None = None
        self.channel: AgentChannel | None = None
        self._attached = anyio.Event()
        self.ended: Ended | None = None
        self.bus = InMemorySubscriptionBus()

    async def list_tools(
        self, ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        await self._attach_once(ctx)
        tools = self.channel.tools() if self.channel is not None else ()
        return types.ListToolsResult(tools=[to_tool(t) for t in tools])

    async def call_tool(self, ctx: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
        await self._attach_once(ctx)
        if self.channel is None:
            return _error(WAITING)
        try:
            result = await self.channel.call(params.name, params.arguments or {})
        except RuntimeError:
            return _error("the kelpye session has ended")
        return to_result(result)

    async def _attach_once(self, ctx: ServerRequestContext[Any]) -> None:
        if self._session is None:
            self._session = ctx.session
            params = ctx.session.client_params
            self._tasks.start_soon(self._attach, hello_from(params.client_info if params else None, self._token))
        if self._token is not None:
            with anyio.move_on_after(ATTACH_SECONDS):
                await self._attached.wait()

    async def _attach(self, hello: AgentHello) -> None:
        try:
            core = await connect(self._socket)
            self.channel = await core.attach_agent(hello)
            self._attached.set()
        except AgentRefused as e:
            return self._end(Ended(f"kelpye refused the attach: {e}"))
        except Exception as e:
            return self._end(Ended(f"can't attach to kelpye at {self._socket}: {e}"))
        await self._tools_changed()
        async for update in self.channel.updates():
            if isinstance(update, ToolsChanged):
                await self._tools_changed()
            else:
                return self._end(Ended(f"kelpye ended the session: {update.reason}", update.error))
        self._end(Ended("the connection to kelpye closed"))

    async def _tools_changed(self) -> None:
        assert self._session is not None
        try:
            await self._session.send_tool_list_changed()
        except (anyio.BrokenResourceError, anyio.ClosedResourceError):
            pass
        await self.bus.publish(ToolsListChanged())

    def _end(self, ended: Ended) -> None:
        self.ended = ended
        self._tasks.cancel_scope.cancel()


async def serve(socket: Path, read_stream: Any, write_stream: Any, token: bytes | None = None) -> Ended | None:
    """Serve MCP on the two streams until the read side closes (None) or
    the bridge ends, attaching with ``token`` if given. Closes the channel
    on the way out (``AgentChannel.close``).
    """
    async with anyio.create_task_group() as tasks:
        bridge = _Bridge(socket, tasks, token)
        server = Server(
            "kelpye",
            version=importlib.metadata.version("kelpye"),
            instructions=INSTRUCTIONS,
            on_list_tools=bridge.list_tools,
            on_call_tool=bridge.call_tool,
            on_subscriptions_listen=ListenHandler(bridge.bus, max_subscriptions=MAX_LISTENERS),
        )
        options = server.create_initialization_options(NotificationOptions(tools_changed=True))
        await server.run(read_stream, write_stream, options)
        tasks.cancel_scope.cancel()
    if bridge.channel is not None:
        with anyio.CancelScope(shield=True):
            await bridge.channel.close()
    return bridge.ended


async def serve_stdio(socket: Path, token: bytes | None = None) -> Ended | None:
    async with stdio_server() as (read_stream, write_stream):
        return await serve(socket, read_stream, write_stream, token)
