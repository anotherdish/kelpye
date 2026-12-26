"""Attaching an Agent Session (ui/client.py ``Core.attach_agent``,
runtime/agent.py "Attach"): the user's approval, refusals and the prompt
only the user's own typing can answer. Runs over the wire too.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import ClassVar

import pytest

from kelpye.interfaces.runtime.agent import AgentAttached
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui import agent as ui_agent
from kelpye.interfaces.ui.agent import MAX_SESSIONS, AgentChannel, AgentHello, AgentRefused, Peer
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    APPROVAL_DELAY,
    WIRE,
    Driver,
    EchoTool,
    agent,
    asked,
    async_test,
    clients_core,
    core,
    editing,
    logged,
    tooled,
)
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

LABEL = re.compile(r"agent:test-agent#(\d+)")


def start(api: UserApi, hello: AgentHello = AGENT_HELLO, peer: Peer | None = None) -> asyncio.Task[AgentChannel]:
    return asyncio.create_task(clients_core(api).attach_agent(hello, peer=peer))


async def refused(attach: asyncio.Task[AgentChannel]) -> str:
    with pytest.raises(AgentRefused) as error:
        await asyncio.wait_for(attach, 5)
    return str(error.value)


def screen(d: Driver) -> str:
    """Every line of the newest Frame: tree Views, floats and the Echo Area."""
    assert d.frame is not None
    out: list[str] = []
    for vf in (*d.frame.views, *d.frame.floats, d.frame.echo):
        out.extend("".join(r.text for r in line.runs) for line in vf.lines)
        if vf.mode_line is not None:
            out.append("".join(r.text for r in vf.mode_line))
    return "\n".join(out)


# --- approval ---------------------------------------------------------------------


@async_test
async def test_an_approved_attach_is_labelled_with_the_agent_name_and_a_number() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        assert LABEL.fullmatch(channel.label)


@async_test
async def test_session_numbers_count_up() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        first = await agent(api, d)
        await first.close()
        second = await agent(api, d)
        m1, m2 = LABEL.fullmatch(first.label), LABEL.fullmatch(second.label)
        assert m1 is not None and m2 is not None and int(m2[1]) > int(m1[1])


@async_test
async def test_attaching_publishes_agent_attached_with_the_session_as_source() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        await until(lambda: any(r.event.label == channel.label for r in logged(api, AgentAttached)))
        [rec] = [r for r in logged(api, AgentAttached) if r.event.label == channel.label]
        assert re.fullmatch(r"core:agent-\d+", rec.source) and re.fullmatch(r"s[0-9a-f]{12}", rec.event.session)


@async_test
async def test_the_approval_shows_the_self_reported_name_and_version_and_the_peer() -> None:
    peer = Peer(4242421, cwd="/tmp/agent-cwd", parent_pid=1, parent_command=("agent-host", "--flag"))
    hello = AgentHello(PROTOCOL_VERSION, "test-agent", "9.8.7")
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api, hello, peer)
        await asked(api, attach)
        facts = [str(os.getpid())] if WIRE else ["4242421", "/tmp/agent-cwd", "agent-host"]
        await until(lambda: all(s in screen(d) for s in ("test-agent", "9.8.7", "self-reported", *facts)))
        await d.press("C-g")
        await refused(attach)


@async_test
async def test_no_is_selected_first() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        active = client(api).prompt.active
        assert active is not None and active.selected is not None
        assert active.candidates[active.selected].label == "no"
        await d.press("C-g")
        await refused(attach)


@async_test
async def test_accepting_before_the_delay_does_nothing_and_typing_restarts_it() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await d.press("RET")
        assert not attach.done() and client(api).prompt.active is not None
        await asyncio.sleep(APPROVAL_DELAY)
        await d.type("e")  # "yes" is now selected, and the delay starts again
        await d.press("RET")
        assert not attach.done() and client(api).prompt.active is not None
        await d.press("C-g")
        await refused(attach)


# --- refusals ---------------------------------------------------------------------


@async_test
async def test_the_user_saying_no_refuses() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await asyncio.sleep(APPROVAL_DELAY)
        await d.press("RET")  # "no" is selected first
        await refused(attach)
        assert client(api).prompt.active is None


@async_test
async def test_c_g_refuses() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await d.press("C-g")
        await refused(attach)


@async_test
async def test_an_unanswered_attach_is_refused_after_attach_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ui_agent, "ATTACH_SECONDS", 0.3)
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await refused(attach)
        await until(lambda: client(api).prompt.active is None)


@async_test
async def test_an_attach_with_no_client_to_ask_is_refused() -> None:
    async with core(tooled, attach=False) as (api, _):
        await refused(start(api))


class OffTool(EchoTool):
    name: ClassVar[str] = "agent-t-off"


@async_test
async def test_an_attach_is_refused_while_no_tool_is_enabled() -> None:
    def setup(api: UserApi) -> None:
        editing(api)
        api.register_extension(OffTool)
        api.configure(OffTool, enabled=False)

    async with core(setup) as (api, _):
        await refused(start(api))
        assert client(api).prompt.active is None


@async_test
async def test_an_attach_is_refused_while_no_tool_is_registered() -> None:
    async with core(editing) as (api, _):
        await refused(start(api))


@async_test
async def test_an_attach_is_refused_while_the_client_has_an_active_prompt() -> None:
    async with core(tooled) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        await refused(start(api))
        active = client(api).prompt.active
        assert active is not None and active.label == "Name: "
        client(api).prompt.cancel()
        await task


@async_test
async def test_a_second_attach_is_refused_while_one_waits_for_approval() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        first = start(api)
        await asked(api, first)
        await refused(start(api))
        assert not first.done()
        await d.press("C-g")
        await refused(first)


def test_attaches_past_max_sessions_are_refused() -> None:
    async def body() -> None:
        async with core(tooled) as (api, d):
            assert d is not None
            for _ in range(MAX_SESSIONS):
                await agent(api, d)
            await refused(start(api))
            assert client(api).prompt.active is None

    asyncio.run(asyncio.wait_for(body(), (MAX_SESSIONS + 4) * (APPROVAL_DELAY + 1)))


# --- only the user's typing answers --------------------------------------------------


@pytest.mark.security
@async_test
async def test_accepting_within_a_second_of_the_prompt_does_nothing() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await d.type("y")
        await d.press("RET")
        assert client(api).prompt.active is not None and not attach.done()
        await asyncio.sleep(APPROVAL_DELAY)
        await d.press("RET")
        channel = await asyncio.wait_for(attach, 5)
        assert LABEL.fullmatch(channel.label)


@pytest.mark.security
@async_test
async def test_fed_keys_cannot_answer_the_approval() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await asyncio.sleep(APPROVAL_DELAY)
        await client(api).keyboard.feed("y RET")
        await asyncio.sleep(0.05)
        active = client(api).prompt.active
        assert active is not None and not attach.done()
        assert active.selected is not None and active.candidates[active.selected].label == "no"
        await d.press("C-g")
        await refused(attach)


@pytest.mark.security
@async_test
async def test_a_submitted_command_cannot_answer_the_approval_and_is_cancelled() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await asyncio.sleep(APPROVAL_DELAY)
        future = await client(api).submit("t-accept")
        assert future.cancelled()
        assert client(api).prompt.active is not None and not attach.done()
        await d.press("C-g")
        await refused(attach)


@pytest.mark.security
@async_test
async def test_an_agent_sessions_calls_on_the_approval_do_nothing() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        await asyncio.sleep(APPROVAL_DELAY)
        session = api.child("session-1", label="Agent", agent_session=True)
        prompt = client(api).prompt
        with session.acting():
            prompt.move(1)
            prompt.accept()
        active = prompt.active
        assert active is not None and active.answerer == "user" and not attach.done()
        assert active.selected is not None and active.candidates[active.selected].label == "no"
        await d.press("C-g")
        await refused(attach)


@pytest.mark.security
@async_test
async def test_cancelling_attach_agent_withdraws_the_prompt() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        attach = start(api)
        await asked(api, attach)
        attach.cancel()
        await until(lambda: client(api).prompt.active is None)
