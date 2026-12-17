"""Prompt ``answerer`` (ui/prompt.py): who may answer a prompt. ``ANYONE``
(the default), ``USER`` (only the user's own typing) or an Agent Session's
owner (only that session; the user can still cancel with C-g). Runs over the
wire too.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from typing import Any

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import AgentChannel
from kelpye.interfaces.ui.prompt import ANYONE, USER, Candidate, PromptCancelled
from kelpye_core_plugins import starter
from tests.unit.interfaces.harness import (
    Driver,
    agent,
    async_test,
    core,
    screen,
    session_owner,
)
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

YES_NO = [Candidate("yes", True), Candidate("no", False)]


def setup(api: UserApi) -> None:
    """The bundled Plugins: the agent Plugin's tools, and RET accepts a prompt."""
    starter.activate(api)


async def or_cancelled(ask: Awaitable[Any]) -> Any:
    try:
        return await ask
    except PromptCancelled:
        return "cancelled"


async def finish(task: asyncio.Task[Any]) -> Any:
    return await asyncio.wait_for(task, 5)


async def still_asking(api: Any, task: asyncio.Task[Any]) -> None:
    await asyncio.sleep(0.05)
    assert not task.done() and client(api).prompt.active is not None


def payload(result: Any) -> Any:
    assert not result.is_error, result
    return json.loads(result.content[0].text)


async def attached(api: Any, d: Driver | None) -> tuple[AgentChannel, str]:
    assert d is not None
    channel = await agent(api, d)
    return channel, await session_owner(api, channel)


# --- ANYONE ------------------------------------------------------------------------


@async_test
async def test_the_default_answerer_is_anyone_and_an_agent_may_answer() -> None:
    async with core(setup) as (api, d):
        channel, _ = await attached(api, d)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        active = client(api).prompt.active
        assert active is not None and active.answerer == ANYONE
        await channel.call("agent-send-keys", {"keys": "b o b RET"})
        assert await finish(task) == "bob"


# --- USER --------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_user_prompt_drops_an_agents_keys_and_submits() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel, _ = await attached(api, d)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: ", answerer=USER))
        active = client(api).prompt.active
        assert active is not None and active.answerer == USER
        await channel.call("agent-send-keys", {"keys": "e v e RET"})
        await channel.call("agent-run-command", {"command": "prompt-accept"})
        await still_asking(api, task)
        assert str(client(api).prompt.active.view.buffer.text) == ""  # type: ignore[union-attr]
        await d.type("bob")
        await d.press("RET")
        assert await finish(task) == "bob"


@pytest.mark.security
@async_test
async def test_a_user_prompt_ignores_an_agent_sessions_calls() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Ok? ", YES_NO, answerer=USER))
        session = api.child("session-1", label="Agent", agent_session=True)
        prompt = client(api).prompt
        with session.acting():
            prompt.move(1)
            prompt.select(1)
            prompt.accept()
            with pytest.raises(PermissionError):
                prompt.active.view.buffer.apply([])  # type: ignore[union-attr]
        await still_asking(api, task)
        assert prompt.active is not None and prompt.active.selected == 0
        prompt.move(1)  # the user's own call
        await d.press("RET")
        assert await finish(task) is False


@pytest.mark.security
@async_test
async def test_user_answers_confirm() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.confirm("Ok? ", answerer=USER))
        assert client(api).prompt.active.answerer == USER  # type: ignore[union-attr]
        await d.press("RET")
        assert await finish(task) is True


# --- an Agent Session --------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_prompt_for_an_agent_session_is_answered_by_it_and_not_by_the_users_typing() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel, owner = await attached(api, d)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: ", answerer=owner))
        active = client(api).prompt.active
        assert active is not None and active.answerer == owner
        await d.type("eve")
        await d.press("RET")
        await still_asking(api, task)
        assert f"for {channel.label}" in screen(d)
        state = payload(await channel.call("agent-get-state", {}))
        assert owner in json.dumps(state) and "eve" not in json.dumps(state)
        await channel.call("agent-send-keys", {"keys": "b o b RET"})
        assert await finish(task) == "bob"


@pytest.mark.security
@async_test
async def test_another_agent_session_cannot_answer_a_prompt_for_a_session() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        _, owner = await attached(api, d)
        task = await start_prompt(api, lambda ctx: or_cancelled(ctx.prompt.choose("Ok? ", YES_NO, answerer=owner)))
        other = api.child("session-x", label="Other", agent_session=True)
        user = api.child("not-a-session")
        for who in (other, user):
            with who.acting():
                client(api).prompt.accept()
        await still_asking(api, task)
        client(api).prompt.cancel()
        assert await finish(task) == "cancelled"


@pytest.mark.security
@async_test
async def test_the_user_can_cancel_a_prompt_for_an_agent_session() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        _, owner = await attached(api, d)
        task = await start_prompt(api, lambda ctx: or_cancelled(ctx.prompt.confirm("Ok? ", answerer=owner)))
        await d.press("RET")
        await still_asking(api, task)
        await d.press("C-g")
        assert await finish(task) == "cancelled"


@async_test
async def test_a_prompt_for_no_attached_session_raises_value_error() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: ", answerer="core:agent-99"))
        with pytest.raises(ValueError):
            await finish(task)
        assert client(api).prompt.active is None


@async_test
async def test_a_prompt_for_a_session_ends_when_the_session_does() -> None:
    async with core(setup) as (api, d):
        channel, owner = await attached(api, d)
        task = await start_prompt(api, lambda ctx: or_cancelled(ctx.prompt.read_text("Name: ", answerer=owner)))
        await channel.close()
        assert await finish(task) == "cancelled"
        await until(lambda: client(api).prompt.active is None)


