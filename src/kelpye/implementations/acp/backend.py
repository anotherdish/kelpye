"""Agent Sessions' backend over the Agent Client Protocol (``agent-client-protocol``,
protocol v1): one agent process per ``AcpConnection``, its sessions routed
to their sinks by session id.

kelpye offers the agent no ``fs`` and no ``terminal``: it
uses its own tools, asked about through ``session/request_permission``
(``permissions.py``), and kelpye's through the MCP Bridge it is given.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Generator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from acp import RequestError, schema
from acp.client.connection import ClientSideConnection

from kelpye.implementations.acp import convert, permissions
from kelpye.implementations.acp.streams import Pipes
from kelpye.implementations.conversations.backend import MODE_OPTION, BackendConnection, BackendSession, BackendSink
from kelpye.interfaces.hosts.host import Process
from kelpye.interfaces.runtime.agent_sessions import (
    AcpPage,
    AgentOption,
    BridgeServer,
    ForkPoint,
    LaunchRefusal,
    LaunchRefused,
    NoticeLevel,
    StopReason,
)
from kelpye.interfaces.runtime.content import Capabilities, Part

log = logging.getLogger("kelpye.acp")

AUTH_REQUIRED = -32000
"""The JSON-RPC error code an agent answers with until the user logs in."""
MAX_ERROR_CHARS = 300
MAX_EARLY = 100
STEER = "session/steering"
"""The extension method adding to a running turn, offered by an agent's
``_meta.steering.supported`` (``claude-agent-acp``)."""


def describe(error: BaseException) -> str:
    return (str(error) or type(error).__name__)[:MAX_ERROR_CHARS]


@dataclass
class _Route:
    sink: BackendSink
    options: tuple[AgentOption, ...] = ()
    muted: bool = False  # a reopen dropping its replay

    def apply(self, update: Any) -> None:
        changed = convert.apply(update, self.sink, self.options)
        if changed is not None:
            self.options = changed


@dataclass
class _Early:
    """Updates of sessions being made: an agent may send them before kelpye has read the session's id."""

    making: int = 0
    updates: list[tuple[str, Any]] = field(default_factory=list)


class _Client:
    """The ``acp.Client`` kelpye is: session updates and permission requests."""

    def __init__(self, routes: dict[str, _Route], server: str, early: _Early) -> None:
        self._routes = routes
        self._server = server
        self._early = early

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        route = self._routes.get(session_id)
        if route is None:
            if self._early.making and len(self._early.updates) < MAX_EARLY:
                self._early.updates.append((session_id, update))
        elif not route.muted or isinstance(update, convert.STATE_UPDATES):
            route.apply(update)

    async def request_permission(self, session_id: str, tool_call: schema.ToolCallUpdate,
                                 options: list[schema.PermissionOption], **kwargs: Any) -> schema.RequestPermissionResponse:
        route = self._routes.get(session_id)
        if route is None or route.muted:
            return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome="cancelled"))
        return await permissions.answer(route.sink, tool_call, options, server=self._server)


class AcpSession(BackendSession):
    def __init__(self, connection: AcpConnection, acp_session: str) -> None:
        self._connection = connection
        self.acp_session = acp_session

    @property
    def _conn(self) -> ClientSideConnection:
        return self._connection.conn

    async def prompt(self, parts: Sequence[Part], meta: Mapping[str, str]) -> StopReason:
        blocks = convert.blocks(parts, self._connection.capabilities)
        try:
            response = await self._conn.prompt(session_id=self.acp_session, prompt=blocks, **meta)
        except RequestError as e:
            route = self._connection.routes.get(self.acp_session)
            if route is not None:
                route.sink.notice(NoticeLevel.ERROR, f"the agent failed the prompt: {describe(e)}")
            return StopReason.ERROR
        return convert.stop_reason(response.stop_reason)

    async def steer(self, parts: Sequence[Part]) -> bool:
        if not self._connection.can_steer:
            return False
        blocks = convert.blocks(parts, self._connection.capabilities)
        try:
            answer = await self._conn.ext_method(STEER, {
                "sessionId": self.acp_session,
                "prompt": [b.model_dump(mode="json", by_alias=True, exclude_none=True) for b in blocks],
                "_meta": {"steering": {"idleBehavior": "promptRequired"}}})
        except (RequestError, ConnectionError, OSError) as e:
            log.info("the agent didn't take a message into its turn: %s", describe(e))
            return False
        return isinstance(answer, dict) and answer.get("outcome") == "injected"

    async def cancel(self) -> None:
        with contextlib.suppress(ConnectionError, OSError):
            await self._conn.cancel(session_id=self.acp_session)

    async def set_option(self, option: str, value: str | bool) -> None:
        route = self._connection.routes.get(self.acp_session)
        if route is None:
            raise RuntimeError("the session is closed")
        if option == MODE_OPTION and not isinstance(value, bool):
            await self._conn.set_session_mode(session_id=self.acp_session, mode_id=value)
            route.options = convert.with_mode(route.options, value)
        else:
            response = await self._conn.set_config_option(config_id=option, session_id=self.acp_session, value=value)
            route.options = convert.options(None, response.config_options)
        route.sink.info(options=route.options)

    async def close(self) -> None:
        if self._connection.can_close:
            with contextlib.suppress(RequestError, ConnectionError, OSError):
                await self._conn.close_session(session_id=self.acp_session)

    def detach(self) -> None:
        self._connection.routes.pop(self.acp_session, None)


class AcpConnection(BackendConnection):
    """One agent process. ``server`` names its MCP Bridge entry, for
    recognising calls to kelpye's own tools."""

    def __init__(self, process: Process, pipes: Pipes, routes: dict[str, _Route], conn: ClientSideConnection,
                 init: schema.InitializeResponse, early: _Early) -> None:
        self.process = process
        self.pipes = pipes
        self.routes = routes
        self.conn = conn
        self.pid = process.pid
        self.auth_methods = tuple(m.name for m in init.auth_methods or ())
        caps = init.agent_capabilities or schema.AgentCapabilities()
        prompt = caps.prompt_capabilities or schema.PromptCapabilities()
        sessions = caps.session_capabilities or schema.SessionCapabilities()
        self.capabilities = Capabilities(embedded_context=bool(prompt.embedded_context))
        self.can_load = bool(caps.load_session)
        self.can_resume = sessions.resume is not None
        self.can_list = sessions.list is not None
        self.can_delete = sessions.delete is not None
        self.can_close = sessions.close is not None
        steering = (init.field_meta or {}).get("steering")
        self.can_steer = isinstance(steering, dict) and steering.get("supported") is True
        self._closed = False
        self._early = early

    @contextlib.contextmanager
    def _making(self) -> Generator[None]:
        self._early.making += 1
        try:
            yield
        finally:
            self._early.making -= 1
            if not self._early.making:
                self._early.updates.clear()

    def _refused(self, e: RequestError, doing: str) -> LaunchRefused:
        if e.code == AUTH_REQUIRED:
            methods = ", ".join(self.auth_methods) or "none it names"
            return LaunchRefused(LaunchRefusal.AUTH_REQUIRED,
                                 f"log in to the agent first, outside kelpye (its ways to log in: {methods})")
        return LaunchRefused(LaunchRefusal.PROTOCOL, f"the agent refused to {doing}: {describe(e)}")

    def _route(self, acp_session: str, sink: BackendSink, modes: Any, config: Any) -> AcpSession:
        route = self.routes.setdefault(acp_session, _Route(sink))
        route.sink = sink
        route.options = convert.options(modes, config)
        sink.info(options=route.options)
        for id, update in self._early.updates:
            if id == acp_session:
                route.apply(update)
        return AcpSession(self, acp_session)

    async def new(self, cwd: PurePosixPath, mcp: Sequence[BridgeServer], sink: BackendSink) -> AcpSession:
        with self._making():
            try:
                response = await self.conn.new_session(cwd=str(cwd), mcp_servers=[convert.mcp_server(m) for m in mcp])
            except RequestError as e:
                raise self._refused(e, "start a session") from None
            return self._route(response.session_id, sink, response.modes, response.config_options)

    async def reopen(self, acp_session: str, cwd: PurePosixPath, mcp: Sequence[BridgeServer], sink: BackendSink,
                     *, replay: bool) -> AcpSession:
        servers: list[convert.McpServer] = [convert.mcp_server(m) for m in mcp]
        try:
            if not replay and self.can_resume:
                with self._making():
                    resumed = await self.conn.resume_session(session_id=acp_session, cwd=str(cwd), mcp_servers=servers)
                    return self._route(acp_session, sink, resumed.modes, resumed.config_options)
            if not self.can_load:
                raise RuntimeError("the agent can't reopen its sessions")
            route = self.routes[acp_session] = _Route(sink, muted=not replay)
            try:
                loaded = await self.conn.load_session(cwd=str(cwd), session_id=acp_session, mcp_servers=servers)
            finally:
                route.muted = False
        except RequestError as e:
            self.routes.pop(acp_session, None)
            raise self._refused(e, "reopen its session") from None
        return self._route(acp_session, sink, loaded.modes if loaded else None,
                           loaded.config_options if loaded else None)

    async def fork(self, at: ForkPoint, cwd: PurePosixPath, mcp: Sequence[BridgeServer],
                   sink: BackendSink) -> AcpSession:
        servers: list[convert.McpServer] = [convert.mcp_server(m) for m in mcp]
        with self._making():
            try:
                forked = await self.conn.fork_session(session_id=at.acp_session, cwd=str(cwd), cursor_id=at.cursor,
                                                      mcp_servers=servers)
            except RequestError as e:
                raise self._refused(e, "branch its session") from None
            return self._route(forked.session_id, sink, forked.modes, forked.config_options)

    async def list(self, cwd: PurePosixPath, cursor: str | None) -> AcpPage:
        if not self.can_list:
            return AcpPage(())
        response = await self.conn.list_sessions(cwd=str(cwd), cursor=cursor)
        return AcpPage(tuple(convert.remote(s) for s in response.sessions), response.next_cursor)

    async def delete(self, acp_session: str) -> None:
        if self.can_delete:
            await self.conn.delete_session(session_id=acp_session)

    async def closed(self) -> str:
        status = await self.process.wait()
        return f"it exited with status {status}" if status >= 0 else f"it was killed by signal {-status}"

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.routes.clear()
        with contextlib.suppress(Exception):  # the process goes whatever the connection does
            await asyncio.wait_for(self.conn.close(), 2)
        await self.pipes.close()
        await self.process.kill()
