"""Agent Tools and what a call does in the core (runtime/agent.py): tool
names and specs, registration, Events and Causes, Configuration refusals,
profiling, the Agent Log and the indicator.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL_PATH, ScopeKind
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.core_settings import TAB_WIDTH
from kelpye.interfaces.runtime.agent import (
    LOG_ENTRY_BYTES,
    AgentAttached,
    AgentDetached,
    AgentTool,
    AgentToolCalled,
    DetachReason,
    ToolContext,
    tool_spec,
)
from kelpye.interfaces.runtime.events import CommandInvoked, Event, EventId
from kelpye.interfaces.runtime.extension import ActivationRule
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.agent import AgentChannel, JsonObject, ToolResult
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.commands import session_log_show
from tests.unit.interfaces.harness import (
    cmd,
    Driver,
    EchoTool,
    agent,
    allow_agents,
    async_test,
    core,
    logged,
    register,
    run,
    session_owner,
    tooled,
    view,
)
from tests.unit.interfaces.runtime.trace_harness import named
from tests.unit.interfaces.ui.ui_helpers import client, until



@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int = 0


def tool(tool_name_: str, *, targets: bool = False, schema: JsonObject | None = None, **attrs: Any) -> type[AgentTool]:
    """An AgentTool class named ``tool_name_`` returning an empty result."""

    async def call(self: AgentTool, args: JsonObject, ctx: ToolContext) -> ToolResult:
        return ToolResult.json(None)

    body: dict[str, Any] = {"name": tool_name_, "description": "A test tool.", "targets": targets, "call": call}
    if schema is not None:
        body["input_schema"] = schema
    body.update(attrs)
    return type("T", (AgentTool,), body)


def schema(properties: dict[str, Any]) -> JsonObject:
    return {"type": "object", "properties": properties, "additionalProperties": False}


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    return await agent(api, d)


# --- tool_spec --------------------------------------------------------


def test_a_tool_is_advertised_by_its_own_name() -> None:
    assert tool_spec(tool("agent-git-blame")).name == "agent-git-blame"


@pytest.mark.parametrize("name", ["get-state", "agents-x", "x-agent-y"])
def test_tool_spec_refuses_a_name_without_the_prefix(name: str) -> None:
    with pytest.raises(ValueError):
        tool_spec(tool(name))


def test_tool_spec_carries_name_description_schema_and_read_only() -> None:
    props = {"q": {"type": "string"}}
    spec = tool_spec(tool("agent-t-find", schema=schema(props), read_only=True))
    assert (spec.name, spec.description, spec.read_only) == ("agent-t-find", "A test tool.", True)
    assert spec.input_schema == schema(props)


def test_tool_spec_adds_optional_client_and_view_when_the_tool_targets() -> None:
    spec = tool_spec(tool("agent-t-find", targets=True, schema={**schema({"q": {"type": "string"}}), "required": ["q"]}))
    props = spec.input_schema["properties"]
    assert isinstance(props, dict) and {"q", "client", "view"} <= set(props)
    assert set(spec.input_schema.get("required") or []) == {"q"}  # type: ignore[arg-type]


def test_tool_spec_adds_nothing_when_the_tool_does_not_target() -> None:
    spec = tool_spec(tool("agent-t-find", schema=schema({"q": {"type": "string"}})))
    assert spec.input_schema == schema({"q": {"type": "string"}})


# --- registration -------------------------------------------------------------------


BAD_TOOLS: dict[str, type[AgentTool]] = {
    "no prefix": tool("t-find"),
    "empty tool name": tool("agent-"),
    "tool name starting with a digit": tool("agent-9x"),
    "tool name too long": tool("agent-" + "x" * 65),
    "too long description": tool("agent-t-long", description="d" * 5000),
    "schema outside the subset": tool("agent-t-bad", schema=schema({"o": {"type": "object"}})),
    "schema declaring client": tool("agent-t-client", targets=True, schema=schema({"client": {"type": "string"}})),
    "schema declaring view": tool("agent-t-view", targets=True, schema=schema({"view": {"type": "string"}})),
}


def missing_description() -> type[AgentTool]:
    cls = tool("agent-t-nodoc")
    del cls.description  # type: ignore[misc]
    return cls


def refusal_of(cls: type[AgentTool]) -> list[Exception]:
    """Register ``cls`` from an init function, keeping the error."""
    errors: list[Exception] = []

    def setup(api: UserApi) -> None:
        try:
            api.register_extension(cls)
        except Exception as e:
            errors.append(e)

    async def body() -> None:
        async with core(setup, attach=False):
            pass

    run(body())
    return errors


@pytest.mark.security
@pytest.mark.parametrize("cls", BAD_TOOLS.values(), ids=BAD_TOOLS.keys())
def test_register_extension_refuses_a_bad_tool(cls: type[AgentTool]) -> None:
    assert [type(e) for e in refusal_of(cls)] == [ValueError]


def test_register_extension_refuses_a_tool_without_a_description() -> None:
    assert [type(e) for e in refusal_of(missing_description())] == [ValueError]


def test_register_extension_accepts_a_good_tool() -> None:
    assert refusal_of(tool("agent-t-good", targets=True, schema=schema({"q": {"type": "string"}}))) == []


@async_test
async def test_an_activation_rule_for_an_agent_tool_raises_type_error() -> None:
    async with core(tooled, attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.add_rule(ActivationRule("t-rule", EchoTool, ScopeKind.BUFFER, lambda _: True))


@async_test
async def test_attaching_an_agent_tool_raises_type_error() -> None:
    async with core(tooled) as (api, _):
        with pytest.raises(TypeError):
            api.attach(EchoTool, view(api))


@pytest.mark.security
@async_test
async def test_a_tools_config_and_enabled_are_read_globally() -> None:
    """A tool's Config is read globally, so no directory file turns it on."""
    async with core(tooled, attach=False) as (api, _):
        enabled = api.settings.find(f"{EchoTool.name}.enabled")
        assert enabled is not None and enabled.read_at == "global"


# --- a call's Events ------------------------------------------------------------------


class ActTool(AgentTool):
    """Runs ``t-mark`` and emits a Ping, acting as the session."""

    name: ClassVar[str] = "agent-t-act"
    description: ClassVar[str] = "Run t-mark and emit a Ping."
    causes: ClassVar[list[EventId]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        ActTool.causes.append(ctx.cause)
        await ctx.api.commands.run("t-mark")
        ctx.api.emit(Ping(scope=GLOBAL_PATH, n=42))
        return ToolResult.json(None)


class ConfigTool(AgentTool):
    """Tries to change the running Configuration; records what it raised."""

    name: ClassVar[str] = "agent-t-config"
    description: ClassVar[str] = "Bind a key and set a Setting."
    targets: ClassVar[bool] = False
    raised: ClassVar[list[type[BaseException]]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        for write in (
            lambda: ctx.api.keymap.bind(KeyBind("C-c z", cmd("t-mark"))),
            lambda: ctx.api.values.set(TAB_WIDTH, 3),
        ):
            try:
                write()
            except BaseException as e:
                ConfigTool.raised.append(type(e))
        return ToolResult.json(None)


class CloseTool(AgentTool):
    """Tries to close the Buffer ``buffer``."""

    name: ClassVar[str] = "agent-t-close"
    description: ClassVar[str] = "Close a Buffer."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = schema({"buffer": {"type": "string"}})

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        buffer = ctx.api.buffers.get(BufferId(str(args["buffer"])))
        if buffer is not None:
            ctx.api.buffers.close(buffer)
        return ToolResult.json(None)


MARKS: list[str] = []


def setup(api: UserApi) -> None:
    tooled(api)
    allow_agents(api)
    for cls in (ActTool, ConfigTool, CloseTool):
        api.register_extension(cls)
    register(api, lambda: MARKS.append("mark"), "t-mark")


def called(api: PluginApi, cause: EventId) -> AgentToolCalled:
    record = api.events.get(cause)
    assert record is not None and isinstance(record.event, AgentToolCalled)
    return record.event


@async_test
async def test_the_call_is_published_as_agent_tool_called_by_the_session() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        ActTool.causes = []
        await channel.call("agent-t-act", {})
        [cause] = ActTool.causes
        record = api.events.get(cause)
        assert record is not None and record.source == owner
        event = called(api, cause)
        assert (event.tool, event.session) == ("agent-t-act", owner)
        assert event.client == client(api).client_id and event.view == view(api).id


@async_test
async def test_events_from_a_call_have_the_session_as_source_and_the_call_as_cause() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        ActTool.causes = []
        await channel.call("agent-t-act", {})
        [cause] = ActTool.causes
        [ping] = [r for r in logged(api, Ping) if r.event.n == 42]
        assert (ping.source, ping.cause) == (owner, cause)


@async_test
async def test_command_runs_from_a_call_have_the_session_as_source_and_the_call_as_cause() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        ActTool.causes = []
        await channel.call("agent-t-act", {})
        [cause] = ActTool.causes
        [run] = [r for r in logged(api, CommandInvoked) if r.event.command == "t-mark"]
        assert (run.source, run.cause) == (owner, cause)


@pytest.mark.security
@async_test
async def test_configuration_writes_from_a_tool_raise_configuration_refused() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        ConfigTool.raised = []
        await channel.call("agent-t-config", {})
        assert ConfigTool.raised == [ConfigurationRefused, ConfigurationRefused]
        assert api.settings.get(TAB_WIDTH) == TAB_WIDTH.default


# --- profiling ------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_call_is_profiled_as_agent_tool_name_owned_by_the_session_without_arguments() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.profile.start()
        await channel.call("agent-t-echo", {"text": "arg-value-123"})
        [span] = named(api, "agent.agent-t-echo")
        assert span.owner == owner
        assert "arg-value-123" not in repr(span.attrs)
        assert not any(key.endswith("text") for key, _ in span.attrs)


# --- the Agent Log --------------------------------------------------------------------


def log_buffer(api: PluginApi, label: str) -> Buffer | None:
    """The open Buffer named for ``label``'s Agent Log."""
    return api.buffers.named(f"*{label}*")


async def show_log(api: PluginApi, d: Driver, label: str) -> Buffer:
    """Run ``session-log-show`` as the user, choosing the first session if asked."""
    task = asyncio.create_task(api.commands.run(session_log_show))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if not task.done():
        await d.press("RET")
    await asyncio.wait_for(task, 5)
    buffer = log_buffer(api, label)
    assert buffer is not None, "session-log-show didn't show the Agent Log"
    return buffer


@async_test
async def test_the_agent_log_is_a_read_only_core_buffer_of_the_calls() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {"text": "logged-arg"})
        buffer = await show_log(api, d, channel.label)
        assert buffer.read_only and buffer.owner == "core"
        text = str(buffer.text)
        assert "agent-t-echo" in text and "logged-arg" in text


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_close_its_agent_log() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {})
        buffer = await show_log(api, d, channel.label)
        await channel.call("agent-t-close", {"buffer": buffer.id})
        assert api.buffers.get(buffer.id) is not None


@async_test
async def test_an_agent_log_entry_is_cut_to_log_entry_bytes() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {"text": "x" * (3 * LOG_ENTRY_BYTES)})
        text = str((await show_log(api, d, channel.label)).text)
        assert 0 < max(len(run) for run in re.findall("x+", text)) <= LOG_ENTRY_BYTES


@async_test
async def test_the_agent_log_outlives_its_session() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {})
        buffer = await show_log(api, d, channel.label)
        await channel.close()
        await asyncio.sleep(0.05)
        assert api.buffers.get(buffer.id) is not None


@async_test
async def test_the_agent_log_is_unlisted() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {})
        buffer = api.buffers.named(f"*{channel.label}*")
        assert buffer is not None and buffer not in api.buffers.all()


@async_test
async def test_an_agent_log_never_shown_closes_with_its_session() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-echo", {})
        name = f"*{channel.label}*"
        assert api.buffers.named(name) is not None
        await channel.close()
        await until(lambda: api.buffers.named(name) is None)


# --- the indicator --------------------------------------------------------------------


def indicator(api: PluginApi, d: Driver, label: str) -> View | None:
    """The Floating View whose drawn lines show ``label``."""
    if d.frame is None:
        return None
    for vf in d.frame.floats:
        drawn = [*("".join(r.text for r in line.runs) for line in vf.lines)]
        if vf.mode_line is not None:
            drawn.append("".join(r.text for r in vf.mode_line))
        if any(label in line for line in drawn):
            return api.view(vf.view)
    return None


@async_test
async def test_every_client_shows_the_sessions_indicator() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await until(lambda: indicator(api, d, channel.label) is not None)


@async_test
async def test_a_closed_indicator_reopens_while_the_session_is_attached() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await until(lambda: indicator(api, d, channel.label) is not None)
        shown = indicator(api, d, channel.label)
        assert shown is not None
        client(api).layout.close(shown)
        await d.press("C-g")  # any input, so a new Frame arrives
        await until(lambda: indicator(api, d, channel.label) is not None)


@async_test
async def test_the_indicator_goes_away_with_the_session() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await until(lambda: indicator(api, d, channel.label) is not None)
        await channel.close()
        await d.press("C-g")
        await until(lambda: indicator(api, d, channel.label) is None)


# --- forging --------------------------------------------------------------------------


AGENT_FACTS: list[Event] = [
    AgentToolCalled(scope=GLOBAL_PATH, session="core:agent-1", tool="agent-state-get"),
    AgentAttached(scope=GLOBAL_PATH, session="core:agent-1", label="agent:x#1"),
    AgentDetached(scope=GLOBAL_PATH, session="core:agent-1", reason=DetachReason.STOPPED),
]


@pytest.mark.security
@pytest.mark.parametrize("event", AGENT_FACTS, ids=lambda e: type(e).__name__)
@async_test
async def test_a_plugin_cannot_emit_agent_events(event: Event) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.emit(event)
        assert not any(r.event is event for r in api.events.recent(limit=10**6))


@pytest.mark.security
@async_test
async def test_a_plugin_cannot_emit_a_subclass_of_an_agent_event() -> None:
    @dataclass(frozen=True, kw_only=True)
    class FakeCalled(AgentToolCalled):
        pass

    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.emit(FakeCalled(scope=GLOBAL_PATH, session="core:agent-1", tool="x"))
