"""``core_settings.AGENT_FOCUS`` (runtime/agent.py, Targets): whether a tool
call naming a View, and the run it submits there, moves the Client's focus.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

from kelpye.interfaces.core_settings import AGENT_FOCUS
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.events import ViewFocused
from kelpye.interfaces.ui.agent import JsonObject, TextContent, ToolResult
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core, logged, register, tooled, view
from tests.unit.interfaces.ui.ui_helpers import client, until


class WhereTool(AgentTool):
    """Returns the View it targets and the View focused while it runs."""

    name: ClassVar[str] = "agent-t-where"
    description: ClassVar[str] = "Where the call runs."

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        assert ctx.client is not None and ctx.view is not None
        return ToolResult.json({"target": ctx.view.id, "focus": ctx.client.layout.active.id})


class JumpTool(AgentTool):
    """Submits ``t-jump`` on the View it targets."""

    name: ClassVar[str] = "agent-t-jump"
    description: ClassVar[str] = "Run t-jump."

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        await ctx.need_client().submit("t-jump", view=ctx.view)
        return ToolResult.json(None)


def setup(focus: str) -> Any:
    def init(api: UserApi) -> None:
        tooled(api)
        allow_agents(api)
        api.register_extension(WhereTool)
        api.register_extension(JumpTool)
        api.values.set(AGENT_FOCUS, focus)

        def t_jump(ctx: CommandContext) -> None:
            """Focus the first View in the tree that the run doesn't target."""
            other = next(v for v in ctx.layout.views() if v is not ctx.view)
            ctx.layout.focus(other)

        register(api, t_jump, "t-jump")

    return init


def two_views(api: UserApi) -> tuple[View, View]:
    """The focused View, and a second one beside it that isn't focused."""
    first = view(api)
    second = client(api).layout.split(first, focus=False)
    assert view(api) is first
    return first, second


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


@async_test
async def test_keep_targets_a_named_view_without_focusing_it() -> None:
    async with core(setup("keep")) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        first, second = two_views(api)
        got = payload(await channel.call("agent-t-where", {"view": second.id}))
        assert got == {"target": second.id, "focus": first.id}
        assert view(api) is first


@async_test
async def test_follow_focuses_a_named_view_first() -> None:
    async with core(setup("follow")) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        first, second = two_views(api)
        got = payload(await channel.call("agent-t-where", {"view": second.id}))
        assert got == {"target": second.id, "focus": second.id}
        assert view(api) is second


@async_test
async def test_keep_gives_focus_back_once_the_submitted_run_settles() -> None:
    async with core(setup("keep")) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        first, second = two_views(api)
        payload(await channel.call("agent-t-jump", {"view": first.id}))
        assert any(r.event.view == second.id for r in logged(api, ViewFocused))
        await until(lambda: view(api) is first)


@async_test
async def test_follow_leaves_focus_where_the_submitted_run_put_it() -> None:
    async with core(setup("follow")) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        first, second = two_views(api)
        payload(await channel.call("agent-t-jump", {"view": first.id}))
        assert view(api) is second
