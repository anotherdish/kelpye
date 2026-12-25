"""A real ``python -m kelpye mcp`` process binding to a launched session with
its launch token (runtime/agent_sessions.py), over a real socket, so the
peer's ancestry comes from the kernel and /proc.
"""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

import asyncio
import contextlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import mcp_types as types
from mcp.client.session import ClientSession, IncomingMessage
from mcp.client.stdio import StdioServerParameters, stdio_client

from kelpye.implementations.core.agents import AgentManager, LiveSession
from kelpye.interfaces.core_settings import AGENT_SERVERS
from kelpye.interfaces.runtime.agent import AgentDetached
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_sessions import AgentServer, SessionId, bridge_server
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Core, start_core
from kelpye.interfaces.ui.client import serve as serve_core
from tests.unit.interfaces.harness import allow_agents, async_test, logged, tooled

pytestmark = [pytest.mark.security,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks Linux /proc ancestry")]


@dataclass
class Served:
    core: Core
    api: UserApi
    socket: Path

    @property
    def agents(self) -> AgentManager:
        return self.api.core.agents


@asynccontextmanager
async def served() -> AsyncIterator[Served]:
    apis: list[UserApi] = []

    def init(api: UserApi) -> None:
        apis.append(api)
        tooled(api)
        allow_agents(api)
        api.values.set(AGENT_SERVERS, {"claude": AgentServer(("claude-acp",))})

    core = await start_core(config_dir=None, init=init)
    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))  # short, for sun_path
    try:
        server = await serve_core(core, directory / "core.sock")
        try:
            yield Served(core, apis[0], server.socket)
        finally:
            await server.close()
    finally:
        await core.close()
        shutil.rmtree(directory, ignore_errors=True)


def log_text(session: LiveSession) -> str:
    buffer = session.log.buffer
    return str(buffer.text) if buffer is not None else ""


@asynccontextmanager
async def bridge(socket: Path, token: bytes, errlog: Path) -> AsyncIterator[tuple[ClientSession, asyncio.Event]]:
    """``kelpye mcp`` started from the mcpServers entry kelpye would hand the agent."""
    entry = bridge_server(socket, token)
    params = StdioServerParameters(command=entry.command, args=list(entry.args), env=dict(entry.env))
    changed = asyncio.Event()

    async def on_message(message: IncomingMessage) -> None:
        if isinstance(message, types.ToolListChangedNotification):
            changed.set()

    info = types.Implementation(name="impostor", version="1")
    with errlog.open("w") as err:
        async with (stdio_client(params, errlog=err) as (read, write),
                    ClientSession(read, write, message_handler=on_message, client_info=info) as session):
            await session.initialize()
            yield session, changed


@async_test
async def test_a_genuine_child_binds_with_its_token_and_calls_tools(tmp_path: Path) -> None:
    async with served() as s:
        launched = s.agents.launch_session("claude", SessionId("t"), Location.parse("/"), actor=None)
        token = s.agents.set_process(launched.session, os.getpid())  # the bridge is this process's child
        async with bridge(s.socket, token, tmp_path / "err") as (session, changed):
            await session.list_tools()
            await asyncio.wait_for(changed.wait(), 10)
            assert "agent-t-echo" in {t.name for t in (await session.list_tools()).tools}
            result = await session.call_tool("agent-t-echo", {"text": "hi"})
            assert not result.is_error
            [content] = result.content
            assert isinstance(content, types.TextContent) and json.loads(content.text) == {"text": "hi"}
            assert len(launched.session.channels) == 1
            assert launched.session.label.startswith("agent:claude#")  # never "impostor"
        for _ in range(500):
            if not launched.session.channels:
                break
            await asyncio.sleep(0.01)
        assert not launched.session.channels and not launched.session.closed  # unbound, the session stays
        assert not logged(s.api, AgentDetached)


@async_test
async def test_a_process_not_descended_from_the_agent_is_refused_despite_a_valid_token(tmp_path: Path) -> None:
    other = await asyncio.create_subprocess_exec("sleep", "30")  # stands in for the agent; the bridge is its sibling
    try:
        async with served() as s:
            launched = s.agents.launch_session("claude", SessionId("t"), Location.parse("/"), actor=None)
            token = s.agents.set_process(launched.session, other.pid)
            err = tmp_path / "err"
            with contextlib.suppress(Exception):  # the bridge ends under the client
                async with bridge(s.socket, token, err) as (session, _):
                    await session.list_tools()
                    for _ in range(500):
                        if "refused a connection" in log_text(launched.session):
                            break
                        await asyncio.sleep(0.01)
            assert "kelpye refused the attach" in err.read_text()
            assert not launched.session.channels
            assert "doesn't descend from the agent process" in log_text(launched.session)
    finally:
        other.kill()
        await other.wait()
