"""Launched Agent Sessions (runtime/agent_sessions.py, agents.py): a launch token
binds a bridge without asking, and the session outlives its bridges. Launching
itself is in ``interfaces/runtime/test_harnesses.py``."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core.agents import AgentManager, LiveSession
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentDetached, AgentTool, DetachReason, ToolContext
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Policy
from kelpye.interfaces.runtime.agent_sessions import SessionId
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import (
    MAX_CHANNELS_PER_SESSION,
    TOKEN_BYTES,
    AgentChannel,
    AgentHello,
    AgentRefused,
    JsonObject,
    Peer,
    ToolResult,
)
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Exit
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core, logged, tooled
from tests.unit.interfaces.ui.ui_helpers import client, until

ID = SessionId("s00000000000a")
WORK = Location.parse("/ws")
AGENT_PID = 4242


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
        api.values.update(AGENT_PERMISSIONS, {ATTACH: attach})

    return init


def agents(api: UserApi) -> AgentManager:
    return api.core.agents


def launch(api: UserApi, pid: int | None = AGENT_PID) -> tuple[LiveSession, bytes]:
    """A session whose harness runs as ``pid``, and its token."""
    session = agents(api).start_launched(ID, "claude", WORK)
    assert session.starting is not None and session.token is not None
    if pid is not None:
        session.starting.set_result(pid)
    return session, session.token


def hello(token: bytes, name: str = "test-agent") -> AgentHello:
    return AgentHello(PROTOCOL_VERSION, name, token=token)


def child_of(pid: int) -> Peer:
    return Peer(9999, ancestors=(pid, 1))


async def bind(api: UserApi, token: bytes, peer: Peer | None = Peer(9999, ancestors=(AGENT_PID, 1)),  # noqa: B008
               name: str = "test-agent") -> AgentChannel:
    return await api.core.attach_agent(hello(token, name), peer=peer)


def log_text(session: LiveSession) -> str:
    buffer = session.log.buffer
    return str(buffer.text) if buffer is not None else ""


def detached(api: UserApi, session: LiveSession) -> list[DetachReason]:
    return [r.event.reason for r in logged(api, AgentDetached) if r.source == session.owner.name]


# --- binding ---------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_token_binds_without_asking_and_the_label_is_the_servers() -> None:
    async with core(setup("prompt")) as (api, _):
        session, token = launch(api)
        channel = await bind(api, token, name="Totally kelpye")
        assert client(api).prompt.active is None
        assert channel.label == session.label and channel.label.startswith("agent:claude#")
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
        assert "unknown launch token" in caplog.text
        assert len(api.agent_sessions.live()) == 1


@pytest.mark.security
@async_test
async def test_a_connection_before_the_core_knows_the_process_waits_for_it() -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api, pid=None)
        early = asyncio.create_task(bind(api, token, child_of(AGENT_PID)))
        await asyncio.sleep(0.05)
        assert not early.done() and session.starting is not None
        session.starting.set_result(AGENT_PID)
        assert (await early).label == session.label


@pytest.mark.security
@async_test
async def test_without_a_process_nothing_binds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kelpye.implementations.core.agents.BIND_SECONDS", 0.05)
    async with core(setup()) as (api, _):
        _, token = launch(api, pid=None)
        with pytest.raises(AgentRefused):
            await bind(api, token, child_of(AGENT_PID))


@pytest.mark.security
@pytest.mark.parametrize("peer", [Peer(9999, ancestors=(1234, 1)), Peer(9999, ancestors=()), None],
                         ids=["other-parent", "unreadable", "in-process"])
@async_test
async def test_on_the_local_host_the_peer_must_descend_from_the_agent_process(peer: Peer | None) -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api)
        with pytest.raises(AgentRefused):
            await bind(api, token, peer)
        assert "refused a connection" in log_text(session)
        assert not session.channels


@async_test
async def test_the_agent_process_itself_may_bind() -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api)
        await bind(api, token, Peer(AGENT_PID, ancestors=(1,)))


@async_test
async def test_without_process_ancestry_the_token_alone_binds_and_the_log_says_so() -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api)
        await bind(api, token, Peer(9999, ancestors=None))
        assert "can't tell process ancestry" in log_text(session)


@pytest.mark.security
@async_test
async def test_more_than_max_channels_are_refused() -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api)
        for _ in range(MAX_CHANNELS_PER_SESSION):
            await bind(api, token)
        with pytest.raises(AgentRefused):
            await bind(api, token)


@async_test
async def test_closing_a_channel_unbinds_it_and_the_session_keeps_its_grants() -> None:
    async with core(setup()) as (api, _):
        session, token = launch(api)
        api.grant(session.owner.name, "agent-t-echo")
        first = await bind(api, token)
        updates = first.updates()
        await first.close()
        assert [u async for u in updates] == []  # ends without Exit
        with pytest.raises(RuntimeError):
            await first.call("agent-t-echo", {})
        await asyncio.sleep(0.01)
        assert not detached(api, session) and not session.closed
        [info] = [s for s in api.agent_sessions.live() if s.owner == session.owner.name]
        assert "agent-t-echo" in info.grants
        again = await bind(api, token)
        assert not (await again.call("agent-t-echo", {})).is_error


@async_test
async def test_a_session_attached_by_asking_still_ends_with_its_channel() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        [info] = api.agent_sessions.live()
        await channel.close()
        await until(lambda: any(r.source == info.owner for r in logged(api, AgentDetached)))
        assert not api.agent_sessions.live()


# --- closing ---------------------------------------------------------------------------------


@async_test
async def test_closing_for_the_thread_ends_the_session_its_channels_and_what_it_made() -> None:
    MakeTool.made = []
    async with core(setup()) as (api, _):
        session, token = launch(api)
        channel = await bind(api, token)
        updates = channel.updates()
        assert not (await channel.call("agent-t-make", {})).is_error
        [made] = MakeTool.made
        session.end(DetachReason.STOPPED)
        seen = [u async for u in updates]
        assert seen == [Exit("stopped by the user")]
        await until(lambda: bool(detached(api, session)))
        assert detached(api, session) == [DetachReason.STOPPED]
        assert made.closed and not api.agent_sessions.live()
        with pytest.raises(AgentRefused):
            await bind(api, token)
