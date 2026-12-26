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
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from kelpye.implementations.core.agents import AgentManager, LiveSession
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentDetached
from kelpye.interfaces.runtime.agent_sessions import SessionId, bridge_server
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


def started(s: Served, pid: int) -> tuple[LiveSession, bytes]:
    """A session whose harness runs as ``pid``, and its token."""
    session = s.agents.start_launched(SessionId("t"), "claude", Location.parse("/"))
    assert session.starting is not None and session.token is not None
    session.starting.set_result(pid)
    return session, session.token


def log_text(session: LiveSession) -> str:
    buffer = session.log.buffer
    return str(buffer.text) if buffer is not None else ""


@asynccontextmanager
async def bridge(socket: Path, token: bytes, errlog: Path) -> AsyncIterator[ClientSession]:
    """``kelpye mcp`` started from the mcpServers entry kelpye would hand the agent."""
    entry = bridge_server(socket, token)
    params = StdioServerParameters(command=entry.command, args=list(entry.args), env=dict(entry.env))
    info = types.Implementation(name="impostor", version="1")
    with errlog.open("w") as err:
        async with (stdio_client(params, errlog=err) as (read, write),
                    ClientSession(read, write, client_info=info) as session):
            await session.initialize()
            yield session


@async_test
async def test_a_genuine_child_binds_with_its_token_and_calls_tools(tmp_path: Path) -> None:
    async with served() as s:
        launched, token = started(s, os.getpid())  # the bridge is this process's child
        async with bridge(s.socket, token, tmp_path / "err") as session:
            # The first listing has them: not every host reads it again when told it changed.
            assert "agent-t-echo" in {t.name for t in (await session.list_tools()).tools}
            result = await session.call_tool("agent-t-echo", {"text": "hi"})
            assert not result.is_error
            [content] = result.content
            assert isinstance(content, types.TextContent) and json.loads(content.text) == {"text": "hi"}
            assert len(launched.channels) == 1
            assert launched.label.startswith("agent:claude#")  # never "impostor"
        for _ in range(500):
            if not launched.channels:
                break
            await asyncio.sleep(0.01)
        assert not launched.channels and not launched.closed  # unbound, the session stays
        assert not logged(s.api, AgentDetached)


@async_test
async def test_a_process_not_descended_from_the_agent_is_refused_despite_a_valid_token(tmp_path: Path) -> None:
    other = await asyncio.create_subprocess_exec("sleep", "30")  # stands in for the agent; the bridge is its sibling
    try:
        async with served() as s:
            launched, token = started(s, other.pid)
            err = tmp_path / "err"
            with contextlib.suppress(Exception):  # the bridge ends under the client
                async with bridge(s.socket, token, err) as session:
                    await session.list_tools()
                    for _ in range(500):
                        if "refused a connection" in log_text(launched):
                            break
                        await asyncio.sleep(0.01)
            assert "kelpye refused the attach" in err.read_text()
            assert not launched.channels
            assert "doesn't descend from the agent process" in log_text(launched)
    finally:
        other.kill()
        await other.wait()
