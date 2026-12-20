"""Agent Permissions in the core (agent_permissions.py, agents.py): how a key decides,
an ask showing a call's arguments so they can't disguise themselves, and
the indicator listing grants."""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core.agent_permissions import consequence_line, deciding_key, shown_args
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.agent_permissions import MAX_CONSEQUENCE
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import JsonObject, ToolResult
from tests.unit.interfaces.harness import (
    agent,
    allow_agents,
    approve,
    async_test,
    core,
    no_installed_plugins,
    prompted,
    screen,
    session_owner,
    tooled,
)
from tests.unit.interfaces.ui.ui_helpers import until


class RunTool(AgentTool):
    """Runs the Command ``command``; ``got`` has its result or exception."""

    name: ClassVar[str] = "agent-t-run"
    description: ClassVar[str] = "Run a Command."
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "additionalProperties": False,
    }
    got: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        command = args["command"]
        assert isinstance(command, str)
        try:
            RunTool.got.append(await ctx.api.commands.run(command))
        except Exception as e:
            RunTool.got.append(e)
        return ToolResult.json(None)


class ConsoleTool(AgentTool):
    """Evaluates as the Console; ``got`` has the exception."""

    name: ClassVar[str] = "agent-t-console"
    description: ClassVar[str] = "Evaluate as the Console."
    got: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        try:
            ConsoleTool.got.append(await ctx.api.python.evaluate("1", console=True))
        except Exception as e:
            ConsoleTool.got.append(e)
        return ToolResult.json(None)


def tools(api: UserApi) -> None:
    tooled(api)
    allow_agents(api)
    api.register_extension(RunTool)
    api.register_extension(ConsoleTool)


@pytest.fixture(autouse=True)
def fresh() -> None:
    RunTool.got = []
    ConsoleTool.got = []


def test_shown_args_escape_line_breaks_and_format_characters() -> None:
    shown = shown_args({"code": "a\nb‮c d"})
    assert "\n" not in shown and "‮" not in shown and " " not in shown
    assert "\\u202e" in shown and "\\u2028" in shown


def test_deciding_key_prefers_exact_then_the_longest_prefix() -> None:
    rules = {"*": "deny", "t-*": "allow", "t-m*": "prompt", "t-mark": "allow"}
    assert deciding_key(rules, "t-mark") == "t-mark"  # type: ignore[arg-type]
    assert deciding_key(rules, "t-more") == "t-m*"  # type: ignore[arg-type]
    assert deciding_key(rules, "x") == "*"  # type: ignore[arg-type]
    assert deciding_key({}, "x") is None


def test_a_consequence_from_a_doc_is_its_first_line_cut_to_the_limit() -> None:
    assert consequence_line("\n  Delete a file.\n\nMore.") == "Delete a file."
    assert len(consequence_line("x" * 500)) == MAX_CONSEQUENCE


@async_test
async def test_the_indicator_drops_a_revoked_permission() -> None:
    def init(api: UserApi) -> None:
        tooled(api)

    async with core(init) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-echo")
        await until(lambda: "+agent-t-echo" in screen(d))
        api.revoke(owner, "agent-t-echo")
        await until(lambda: "+agent-t-echo" not in screen(d))


@pytest.mark.security
@async_test
async def test_an_agents_reload_config_asks_listing_the_changed_files_and_records_the_approver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_installed_plugins(monkeypatch)
    async with core(tools) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        call = asyncio.create_task(channel.call("agent-t-run", {"command": "config-reload"}))
        await prompted(api)
        await until(lambda: "Config files changed since the last load:" in screen(d))
        await approve(d)
        await asyncio.wait_for(call, 5)
        [report] = RunTool.got
        assert isinstance(report, str) and "approved by user" in report


@pytest.mark.security
@async_test
async def test_an_agent_cant_evaluate_as_the_console() -> None:
    async with core(tools) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        await channel.call("agent-t-console", {})
        assert [type(e) for e in ConsoleTool.got] == [PermissionError]
