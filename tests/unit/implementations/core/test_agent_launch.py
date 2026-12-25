"""Launched Agent Sessions (runtime/agent_sessions.py, agents.py): launching
is the approval, a launch token binds a bridge without asking, and the
session outlives its bridges."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core.agents import AgentManager, LiveSession, Launched
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, AGENT_SERVERS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.agent import AgentAttached, AgentDetached, AgentTool, DetachReason, ToolContext
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.agent_permissions import ATTACH
from kelpye.interfaces.runtime.agent_sessions import AgentServer, LaunchRefusal, LaunchRefused, SessionId
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import (
    MAX_CHANNELS_PER_SESSION,
    MAX_SESSIONS,
    TOKEN_BYTES,
    AgentChannel,
    AgentHello,
    AgentRefused,
    JsonObject,
    Peer,
    ToolResult,
)
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Exit
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core, logged, tooled
from tests.unit.interfaces.ui.ui_helpers import client, until

ID = SessionId("s00000000000a")
WORK = Location.parse("/ws")
AGENT_PID = 4242
SERVERS = {"claude": AgentServer(("claude-acp",), {"API_KEY": "s3cret"})}


class MakeTool(AgentTool):
    """Creates a Buffer acting as the session."""

    name: ClassVar[str] = "agent-t-make"
    description: ClassVar[str] = "Make a Buffer."
    targets: ClassVar[bool] = False
    made: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        MakeTool.made.append(ctx.api.buffers.create("*made*"))
        return ToolResult.json(None)


def setup(attach: Policy = "prompt") -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        tooled(api)
        allow_agents(api)
        api.register_extension(MakeTool)
        api.values.set(AGENT_SERVERS, SERVERS)
        api.values.update(AGENT_PERMISSIONS, {ATTACH: attach})

    return init


def agents(api: UserApi) -> AgentManager:
    return api.core.agents


def launch(api: UserApi, server: str = "claude") -> Launched:
    return agents(api).launch_session(server, ID, WORK, actor=None)


def hello(token: bytes, name: str = "test-agent") -> AgentHello:
    return AgentHello(PROTOCOL_VERSION, name, token=token)


def child_of(pid: int) -> Peer:
    return Peer(9999, ancestors=(pid, 1))


async def bind(api: UserApi, token: bytes, peer: Peer | None = None, name: str = "test-agent") -> AgentChannel:
    return await api.core.attach_agent(hello(token, name), peer=peer)


def log_text(session: LiveSession) -> str:
    buffer = session.log.buffer
    return str(buffer.text) if buffer is not None else ""


def detached(api: UserApi, session: LiveSession) -> list[DetachReason]:
    return [r.event.reason for r in logged(api, AgentDetached) if r.source == session.owner.name]


# --- launching -------------------------------------------------------------------------------


@pytest.mark.parametrize("attach", ["prompt", "allow"])
@async_test
async def test_launching_is_the_approval_and_never_asks(attach: Policy) -> None:
    async with core(setup(attach)) as (api, _):
        launched = launch(api)
        assert client(api).prompt.active is None
        assert len(launched.token) == TOKEN_BYTES
        info = launched.session.info
        assert info.label.startswith("agent:claude#") and (info.id, info.name, info.directory) == (ID, "claude", WORK)
        await until(lambda: any(r.event.label == info.label for r in logged(api, AgentAttached)))
        assert info.live.owner in {s.live.owner for s in api.agent_sessions.live()}
        await bind(api, launched.token)
        assert not [n for n in api.notifications.history() if n.key == ATTACH.name]  # only an unasked attach is notified


@pytest.mark.security
@async_test
async def test_agent_attach_denied_refuses_the_launch() -> None:
    async with core(setup("deny")) as (api, _):
        with pytest.raises(LaunchRefused) as e:
            launch(api)
        assert e.value.reason is LaunchRefusal.ATTACH_DENIED and not api.agent_sessions.live()


@pytest.mark.security
@async_test
async def test_an_agent_session_cant_launch_an_agent() -> None:
    async with core(setup("allow")) as (api, _):
        launched = launch(api)
        for actor in (launched.session.owner, launched.session.owner.child("helper")):
            with pytest.raises(LaunchRefused) as e:
                agents(api).launch_session("claude", ID, WORK, actor=actor)
            assert e.value.reason is LaunchRefusal.AGENT_ACTOR
        assert len(api.agent_sessions.live()) == 1


@async_test
async def test_only_configured_servers_launch() -> None:
    async with core(setup()) as (api, _):
        with pytest.raises(LaunchRefused) as e:
            launch(api, "gemini")
        assert e.value.reason is LaunchRefusal.UNKNOWN_SERVER


@async_test
async def test_launches_past_max_sessions_are_refused() -> None:
    async with core(setup()) as (api, _):
        for _ in range(MAX_SESSIONS):
            launch(api)
        with pytest.raises(LaunchRefused) as e:
            launch(api)
        assert e.value.reason is LaunchRefusal.TOO_MANY_SESSIONS


# --- binding ---------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_token_binds_without_asking_and_the_label_is_the_servers() -> None:
    async with core(setup("prompt")) as (api, _):
        launched = launch(api)
        channel = await bind(api, launched.token, name="Totally kelpye")
        assert client(api).prompt.active is None
        assert channel.label == launched.session.label and channel.label.startswith("agent:claude#")
        result = await channel.call("agent-t-echo", {"text": "hi"})
        assert not result.is_error


@pytest.mark.security
@async_test
async def test_an_unknown_token_is_refused_without_asking(caplog: pytest.LogCaptureFixture) -> None:
    async with core(setup("prompt")) as (api, _):
        launch(api)
        with caplog.at_level(logging.WARNING, logger="kelpye.agents"), pytest.raises(AgentRefused):
            await bind(api, b"x" * TOKEN_BYTES)
        assert client(api).prompt.active is None
        assert "unknown or replaced launch token" in caplog.text
        assert len(api.agent_sessions.live()) == 1


@pytest.mark.security
@async_test
async def test_a_replaced_token_stops_working() -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        new = agents(api).set_process(launched.session, AGENT_PID)
        assert new != launched.token
        with pytest.raises(AgentRefused):
            await bind(api, launched.token, child_of(AGENT_PID))
        await bind(api, new, child_of(AGENT_PID))


@pytest.mark.security
@pytest.mark.parametrize("peer", [Peer(9999, ancestors=(1234, 1)), Peer(9999, ancestors=()), None],
                         ids=["other-parent", "unreadable", "in-process"])
@async_test
async def test_on_the_local_host_the_peer_must_descend_from_the_agent_process(peer: Peer | None) -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        token = agents(api).set_process(launched.session, AGENT_PID)
        with pytest.raises(AgentRefused):
            await bind(api, token, peer)
        assert "refused a connection" in log_text(launched.session)
        assert not launched.session.channels


@async_test
async def test_the_agent_process_itself_may_bind() -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        token = agents(api).set_process(launched.session, AGENT_PID)
        await bind(api, token, Peer(AGENT_PID, ancestors=(1,)))


@async_test
async def test_without_process_ancestry_the_token_alone_binds_and_the_log_says_so() -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        token = agents(api).set_process(launched.session, AGENT_PID)
        await bind(api, token, Peer(9999, ancestors=None))
        assert "can't tell process ancestry" in log_text(launched.session)


@pytest.mark.security
@async_test
async def test_more_than_max_channels_are_refused() -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        for _ in range(MAX_CHANNELS_PER_SESSION):
            await bind(api, launched.token)
        with pytest.raises(AgentRefused):
            await bind(api, launched.token)


@async_test
async def test_closing_a_channel_unbinds_it_and_the_session_keeps_its_grants() -> None:
    async with core(setup()) as (api, _):
        launched = launch(api)
        session = launched.session
        api.grant(session.owner.name, "acp-edit")
        first = await bind(api, launched.token)
        updates = first.updates()
        await first.close()
        assert [u async for u in updates] == []  # ends without Exit
        with pytest.raises(RuntimeError):
            await first.call("agent-t-echo", {})
        await asyncio.sleep(0.01)
        assert not detached(api, session) and not session.closed
        [info] = [s for s in api.agent_sessions.live() if s.live.owner == session.owner.name]
        assert "acp-edit" in info.live.grants
        again = await bind(api, launched.token)
        assert not (await again.call("agent-t-echo", {})).is_error


@async_test
async def test_a_session_attached_by_asking_still_ends_with_its_channel() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        [info] = api.agent_sessions.live()
        await channel.close()
        await until(lambda: any(r.source == info.live.owner for r in logged(api, AgentDetached)))
        assert not api.agent_sessions.live()


# --- closing ---------------------------------------------------------------------------------


@async_test
async def test_closing_for_the_thread_ends_the_session_its_channels_and_what_it_made() -> None:
    MakeTool.made = []
    async with core(setup()) as (api, _):
        launched = launch(api)
        session = launched.session
        channel = await bind(api, launched.token)
        updates = channel.updates()
        assert not (await channel.call("agent-t-make", {})).is_error
        [made] = MakeTool.made
        agents(api).close(session, DetachReason.STOPPED)
        seen = [u async for u in updates]
        assert seen == [Exit("stopped by the user")]
        await until(lambda: bool(detached(api, session)))
        assert detached(api, session) == [DetachReason.STOPPED]
        assert made.closed and not api.agent_sessions.live()
        with pytest.raises(AgentRefused):
            await bind(api, launched.token)


# --- resolving the server's program ----------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_server_program_on_path_inside_an_untrusted_workspace_is_skipped() -> None:
    host = FakeHost({"/": None, "/ws": None, "/ws/node_modules": None, "/ws/node_modules/.bin": None,
                     "/ws/node_modules/.bin/claude-acp": b"elf", "/usr": None, "/usr/bin": None,
                     "/usr/bin/claude-acp": b"elf"})
    servers = {"claude": AgentServer(("claude-acp",), {"PATH": "/ws/node_modules/.bin:/usr/bin"}),
               "inside": AgentServer(("claude-acp",), {"PATH": "/ws/node_modules/.bin"})}

    def init(api: UserApi) -> None:
        setup()(api)
        api.values.set(AGENT_SERVERS, servers)

    async with core(init, attach=False) as (api, _):
        ws = Workspace(Location.parse("/ws"))
        program, entry = await agents(api).resolve_server("claude", host, ws)
        assert program.argv == ("/usr/bin/claude-acp",) and not program.inside and entry is servers["claude"]
        program, _ = await agents(api).resolve_server("claude", host, None)
        assert program.argv == ("/ws/node_modules/.bin/claude-acp",)
        with pytest.raises(LaunchRefused) as e:
            await agents(api).resolve_server("inside", host, ws)
        assert e.value.reason is LaunchRefusal.NOT_FOUND
        with pytest.raises(LaunchRefused) as e:
            await agents(api).resolve_server("gemini", host, ws)
        assert e.value.reason is LaunchRefusal.UNKNOWN_SERVER
