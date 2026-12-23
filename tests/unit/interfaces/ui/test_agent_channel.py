"""An attached Agent Session's channel (ui/agent.py ``AgentChannel``): the
tool list and its updates, calls and their error results, concurrency,
and ending a session. Runs over the wire too.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
from collections.abc import AsyncIterator
from typing import Annotated, Any, ClassVar

import pytest

from kelpye.interfaces.commands import session_stop
from kelpye.interfaces.runtime.agent import AgentDetached, AgentTool, DetachReason, ToolContext, tool_spec
from kelpye.interfaces.runtime.command import Ask
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.agent import (
    MAX_CALLS,
    MAX_RESULT_BYTES,
    AgentChannel,
    AgentUpdate,
    JsonObject,
    TextContent,
    ToolResult,
    ToolsChanged,
    ToolSpec,
)
from kelpye.interfaces.ui.client import Exit
from tests.unit.interfaces.harness import (
    Driver,
    EchoTool,
    agent,
    allow_agents,
    async_test,
    core,
    logged,
    register,
    session_owner,
    tooled,
)
from tests.unit.interfaces.ui.ui_helpers import client, until


class OtherTool(EchoTool):
    name: ClassVar[str] = "agent-t-other"


class OtherPlugin(Plugin):
    """A Plugin enabled at runtime, registering ``OtherTool``."""

    name: ClassVar[str] = "t-other"

    def activate(self, api: PluginApi) -> None:
        api.register_extension(OtherTool)


class FailTool(AgentTool):
    name: ClassVar[str] = "agent-t-fail"
    description: ClassVar[str] = "Raise."
    targets: ClassVar[bool] = False

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("it broke\nsecond line")


class HugeTool(AgentTool):
    name: ClassVar[str] = "agent-t-huge"
    description: ClassVar[str] = "Return too much."
    targets: ClassVar[bool] = False

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        return ToolResult.text("x" * (MAX_RESULT_BYTES + 1))


class GateTool(AgentTool):
    """Waits for ``release``; counts starts and cancellations."""

    name: ClassVar[str] = "agent-t-gate"
    description: ClassVar[str] = "Wait for the test."
    targets: ClassVar[bool] = False
    started: ClassVar[list[int]] = []
    cancelled: ClassVar[list[int]] = []
    release: ClassVar[asyncio.Event | None] = None

    @classmethod
    def reset(cls) -> asyncio.Event:
        cls.started, cls.cancelled, cls.release = [], [], asyncio.Event()
        return cls.release

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        GateTool.started.append(1)
        try:
            assert GateTool.release is not None
            await GateTool.release.wait()
        except asyncio.CancelledError:
            GateTool.cancelled.append(1)
            raise
        return ToolResult.text("done")


class SubmitTool(AgentTool):
    """Submits ``t-ask-name`` as input, then waits forever."""

    name: ClassVar[str] = "agent-t-submit"
    description: ClassVar[str] = "Submit t-ask-name and wait."

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        await ctx.need_client().submit("t-ask-name")
        await asyncio.Event().wait()
        return ToolResult.text("unreachable")


NAMES: list[str] = []


def setup(api: UserApi) -> None:
    tooled(api)
    allow_agents(api)
    for cls in (FailTool, HugeTool, GateTool, SubmitTool):
        api.register_extension(cls)

    def t_ask_name(name: Annotated[str, Ask("Name: ")]) -> None:
        NAMES.append(name)

    register(api, t_ask_name, "t-ask-name")


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    return await agent(api, d)


async def next_update(updates: AsyncIterator[AgentUpdate]) -> AgentUpdate:
    return await asyncio.wait_for(anext(updates), 5)


async def until_tools_changed(updates: AsyncIterator[AgentUpdate], tool: str) -> ToolsChanged:
    """The first ``ToolsChanged`` listing ``tool``."""
    while True:
        update = await next_update(updates)
        if isinstance(update, ToolsChanged) and tool in names(update.tools):
            return update


def by_name(spec: ToolSpec) -> str:
    return spec.name


def names(tools: Any) -> list[str]:
    return [t.name for t in tools]


def one_line_error(result: ToolResult) -> str:
    assert result.is_error
    [content] = result.content
    assert isinstance(content, TextContent)
    assert content.text and "\n" not in content.text and "Traceback" not in content.text
    return content.text


@pytest.fixture
def no_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    """No installed Plugins, so a Reload imports no package again."""
    real = importlib.metadata.entry_points

    def entry_points(**kw: Any) -> Any:
        return importlib.metadata.EntryPoints([]) if kw.get("group") == "kelpye.plugins" else real(**kw)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)


# --- the tool list ------------------------------------------------------------------


@async_test
async def test_tools_are_the_specs_of_the_enabled_tools() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        expected = [tool_spec(c) for c in (EchoTool, FailTool, HugeTool, GateTool, SubmitTool)]
        assert sorted(channel.tools(), key=by_name) == sorted(expected, key=by_name)


@async_test
async def test_tools_keep_a_stable_order() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        first = names(channel.tools())
        api.enable(OtherPlugin)
        assert [n for n in names(channel.tools()) if n != "agent-t-other"] == first


@async_test
async def test_a_disabled_tool_is_not_listed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        updates = channel.updates()
        api.configure(FailTool, enabled=False)
        await next_update(updates)
        assert "agent-t-fail" not in names(channel.tools())
        assert "agent-t-echo" in names(channel.tools())


@async_test
async def test_registering_a_tool_sends_tools_changed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        updates = channel.updates()
        api.enable(OtherPlugin)
        update = await next_update(updates)
        assert isinstance(update, ToolsChanged) and "agent-t-other" in names(update.tools)
        assert list(update.tools) == list(channel.tools())


@async_test
async def test_unloading_a_tools_plugin_sends_tools_changed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        updates = channel.updates()
        api.enable(OtherPlugin)
        await until_tools_changed(updates, "agent-t-other")
        api.disable(OtherPlugin)
        update = await next_update(updates)
        assert isinstance(update, ToolsChanged) and "agent-t-other" not in names(update.tools)


@async_test
async def test_disabling_a_tool_sends_tools_changed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        updates = channel.updates()
        api.configure(FailTool, enabled=False)
        update = await next_update(updates)
        assert isinstance(update, ToolsChanged) and "agent-t-fail" not in names(update.tools)


@async_test
async def test_a_reload_that_adds_a_tool_sends_tools_changed(no_plugins: None) -> None:
    loads = [0]

    def reloading(api: UserApi) -> None:
        setup(api)
        loads[0] += 1
        if loads[0] > 1:
            api.enable(OtherPlugin)

    async with core(reloading) as (api, d):
        channel = await attached(api, d)
        updates = channel.updates()
        await api.commands.run("config-reload")
        await until_tools_changed(updates, "agent-t-other")


# --- error results ----------------------------------------------------------------


@async_test
async def test_an_unknown_tool_is_an_error_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        one_line_error(await channel.call("agent-t-nope", {}))


@async_test
async def test_a_disabled_tool_is_an_error_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        api.configure(EchoTool, enabled=False)
        one_line_error(await channel.call("agent-t-echo", {"text": "x"}))


@pytest.mark.security
@pytest.mark.parametrize("args", [[1], "text", None, 3])
@async_test
async def test_args_that_are_not_an_object_are_an_error_result(args: Any) -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        one_line_error(await channel.call("agent-t-echo", args))


@pytest.mark.security
@pytest.mark.parametrize("args", [{"text": 1}, {"other": "x"}])
@async_test
async def test_args_failing_the_schema_are_an_error_result(args: JsonObject) -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        one_line_error(await channel.call("agent-t-echo", args))


@async_test
async def test_a_tool_exception_is_a_one_line_error_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        assert "it broke" in one_line_error(await channel.call("agent-t-fail", {}))


@async_test
async def test_a_result_over_max_result_bytes_is_an_error_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        one_line_error(await channel.call("agent-t-huge", {}))


@async_test
async def test_a_valid_call_returns_the_tools_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        assert await channel.call("agent-t-echo", {"text": "hi"}) == ToolResult.json({"text": "hi"})


# --- concurrency and cancelling -----------------------------------------------------


@async_test
async def test_at_most_max_calls_run_at_once_and_the_rest_wait() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        release = GateTool.reset()
        calls = [asyncio.create_task(channel.call("agent-t-gate", {})) for _ in range(MAX_CALLS + 2)]
        await until(lambda: len(GateTool.started) >= MAX_CALLS)
        await asyncio.sleep(0.1)
        assert len(GateTool.started) == MAX_CALLS
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*calls), 5)
        assert not any(r.is_error for r in results) and len(GateTool.started) == MAX_CALLS + 2


@async_test
async def test_cancelling_a_call_cancels_the_tool() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        GateTool.reset()
        call = asyncio.create_task(channel.call("agent-t-gate", {}))
        await until(lambda: GateTool.started == [1])
        call.cancel()
        await until(lambda: GateTool.cancelled == [1])


@async_test
async def test_cancelling_a_call_leaves_a_run_it_submitted_running() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        NAMES.clear()
        call = asyncio.create_task(channel.call("agent-t-submit", {}))
        await until(lambda: client(api).prompt.active is not None)
        call.cancel()
        await asyncio.sleep(0.05)
        assert client(api).prompt.active is not None
        await d.type("bob")
        await d.press("RET")
        await until(lambda: NAMES == ["bob"])


# --- ending ---------------------------------------------------------------------------


@async_test
async def test_close_publishes_agent_detached_once() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        await channel.close()
        await channel.close()
        await until(lambda: any(r.event.session == owner for r in logged(api, AgentDetached)))
        await asyncio.sleep(0.05)
        assert len([r for r in logged(api, AgentDetached) if r.event.session == owner]) == 1


@async_test
async def test_a_call_after_close_raises_runtime_error() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        await channel.close()
        with pytest.raises(RuntimeError):
            await channel.call("agent-t-echo", {})


async def stop_as_user(api: PluginApi, d: Driver) -> None:
    """Run ``session-stop`` as the user, choosing the first session if asked."""
    task = asyncio.create_task(api.commands.run(session_stop))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if not task.done():
        await d.press("RET")
    await asyncio.wait_for(task, 5)


@async_test
async def test_agent_stop_ends_the_session_with_exit() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        updates = channel.updates()
        await stop_as_user(api, d)
        while not isinstance(await next_update(updates), Exit):
            pass
        await until(lambda: any(r.event.session == owner for r in logged(api, AgentDetached)))
        [rec] = [r for r in logged(api, AgentDetached) if r.event.session == owner]
        assert rec.event.reason is DetachReason.STOPPED


@async_test
async def test_updates_end_after_exit() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        updates = channel.updates()
        await stop_as_user(api, d)
        seen = [u async for u in updates]
        assert isinstance(seen[-1], Exit)


@async_test
async def test_the_session_survives_reload_config(no_plugins: None) -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        label = channel.label
        await api.commands.run("config-reload")
        assert channel.label == label
        assert await channel.call("agent-t-echo", {"text": "after"}) == ToolResult.json({"text": "after"})


@async_test
async def test_a_session_has_no_client_of_its_own() -> None:
    async with core(setup) as (api, d):
        before = len(api.clients())
        await attached(api, d)
        assert len(api.clients()) == before
