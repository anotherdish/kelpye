"""The bundled ``agent`` Plugin (kelpye_core_plugins/agent/interfaces): the built-in
Agent Tools after ``own_init``, and the Command schema they advertise.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Annotated, Any

import pytest

from kelpye.interfaces.runtime.agent_permissions import Tool
from kelpye.implementations.core.params import command_params
from kelpye.interfaces.config.scope import GLOBAL, Provenance
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.agent import AgentToolCalled
from kelpye.interfaces.runtime.command import Ask, CommandContext, CommandSpec, PendingArg, command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.ui.agent import AgentChannel, Peer, TextContent, ToolResult, check_schema
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.agent.interfaces import BUILTIN_TOOLS, MAX_READ_LINES, command_schema
from tests import own_init
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    WIRE,
    Driver,
    agent,
    allow_agents,
    async_test,
    core,
    logged,
    register,
)
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

# --- command_schema ---------------------------------------------------------------------


def spec(fn: Callable[..., Any]) -> CommandSpec:
    return CommandSpec("t-cmd", "", fn, Provenance("user", GLOBAL), command_params(fn), command("t-cmd")(fn))


def injected(ctx: CommandContext, view: View, buffer: Buffer, name: str) -> None: ...


def scalars(s: str, i: int, b: bool) -> None: ...


def secret(user: str, password: Annotated[str, Ask("Password: ", secret=True)]) -> None: ...


def other_types(name: str, ratio: float, tags: list[str], extra: dict[str, int]) -> None: ...


def optional(
    need: str,
    asked: Annotated[str, Ask("Name: ")],
    count: Annotated[int, PendingArg()] = 1,
    flag: bool = False,
    maybe: str | None = None,
) -> None: ...


def properties(fn: Callable[..., Any]) -> dict[str, Any]:
    schema = command_schema(spec(fn))
    props = schema["properties"]
    assert isinstance(props, dict)
    return props


def required(fn: Callable[..., Any]) -> set[str]:
    return set(command_schema(spec(fn)).get("required") or [])  # type: ignore[arg-type]


def test_command_schema_passes_check_schema() -> None:
    for fn in (injected, scalars, secret, other_types, optional):
        schema = command_schema(spec(fn))
        assert check_schema(schema) == schema


def test_command_schema_leaves_out_injected_parameters() -> None:
    assert set(properties(injected)) == {"name"}


def test_command_schema_maps_str_int_and_bool() -> None:
    props = properties(scalars)
    assert {k: v["type"] for k, v in props.items()} == {"s": "string", "i": "integer", "b": "boolean"}
    assert required(scalars) == {"s", "i", "b"}


@pytest.mark.security
def test_command_schema_leaves_out_secret_ask_parameters() -> None:
    assert set(properties(secret)) == {"user"}


def test_command_schema_leaves_out_parameters_of_other_types() -> None:
    assert set(properties(other_types)) == {"name"}


def test_ask_pending_arg_and_default_parameters_are_optional() -> None:
    assert set(properties(optional)) == {"need", "asked", "count", "flag", "maybe"}
    assert required(optional) == {"need"}


def test_an_optional_parameter_does_not_accept_null() -> None:
    assert properties(optional)["maybe"]["type"] == "string"


# --- the built-in tools ---------------------------------------------------------------


NAMES: list[str] = []


def setup(api: UserApi) -> None:
    own_init.activate(api)
    allow_agents(api, Tool("agent-read-clipboard"))
    def t_add(a: int, b: int) -> int:
        return a + b

    register(api, t_add, "t-add")

    def t_fail() -> None:
        raise ValueError("no luck")

    register(api, t_fail, "t-fail")

    def t_greet(name: Annotated[str, Ask("Name: ")]) -> None:
        NAMES.append(name)

    register(api, t_greet, "t-greet")
    register_with_local_annotations(api)


def register_with_local_annotations(api: UserApi) -> None:
    # LocalAsk resolves only while this function runs, as for a Plugin
    # that imports its types inside activate.
    from kelpye.interfaces.runtime.command import Ask as LocalAsk

    def t_local(path: Annotated[str, LocalAsk("Path: ")]) -> None: ...

    register(api, t_local, "t-local")


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


async def attached(api: UserApi, d: Driver | None, **kw: Any) -> AgentChannel:
    assert d is not None
    return await agent(api, d, **kw)


def entry_with(value: Any, label: str) -> Any:
    """The innermost dict or list in ``value`` that holds ``label`` as a value."""
    if isinstance(value, dict):
        for v in value.values():
            found = entry_with(v, label)
            if found is not None:
                return found
        return value if label in value.values() else None
    if isinstance(value, list):
        for v in value:
            found = entry_with(v, label)
            if found is not None:
                return found
    return None


@async_test
async def test_the_starter_advertises_every_builtin_tool() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        assert BUILTIN_TOOLS <= {t.name for t in channel.tools()}


@async_test
async def test_read_buffer_returns_at_most_max_read_lines() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        api.buffers.create("t-long", text="\n".join(f"line {i}" for i in range(MAX_READ_LINES + 500)))
        got = payload(await channel.call("agent-buffer-read", {"buffer": "t-long"}))
        assert got["truncated"] is True
        assert len(got["text"].splitlines()) == MAX_READ_LINES


@async_test
async def test_run_command_reports_a_completed_run_and_its_result() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-run", {"command": "t-add", "args": {"a": 1, "b": 2}}))
        assert got["outcome"] == "completed" and "3" in str(got["result"])


@async_test
async def test_run_command_reports_a_failed_run_and_its_error() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-run", {"command": "t-fail"}))
        assert got["outcome"] == "failed" and "no luck" in str(got["error"])


@async_test
async def test_run_command_reports_a_run_waiting_for_the_user_with_its_prompt() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-run", {"command": "t-greet"}))
        assert got["outcome"] == "waiting"
        assert "Name: " in json.dumps(got["prompt"]) and channel.label in json.dumps(got["prompt"])
        client(api).prompt.cancel()


@async_test
async def test_send_keys_answers_a_prompt() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        NAMES.clear()
        await channel.call("agent-command-run", {"command": "t-greet"})
        payload(await channel.call("agent-keys-send", {"keys": "b o b RET"}))
        await until(lambda: NAMES == ["bob"])


@pytest.mark.security
@async_test
async def test_get_state_hides_a_secret_prompts_input() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        await d.type("hunter2")
        result = await channel.call("agent-state-get", {})
        assert "hunter2" not in json.dumps(payload(result), ensure_ascii=False)
        client(api).prompt.cancel()
        await task


@pytest.mark.security
@async_test
async def test_get_state_hides_another_sessions_peer() -> None:
    async with core(setup) as (api, d):
        cwd = os.getcwd() if WIRE else "/tmp/peer-of-b"
        a = await attached(api, d)
        b = await attached(api, d, hello=AGENT_HELLO, peer=Peer(os.getpid(), cwd=cwd))
        state = payload(await a.call("agent-state-get", {}))
        entry = entry_with(state, b.label)
        assert entry is not None, "get_state doesn't list the other session"
        assert cwd not in json.dumps(entry)


@async_test
async def test_read_clipboard_returns_the_text_and_is_logged_as_a_tool_call() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        d.clipboard = "clip text"
        result = await channel.call("agent-read-clipboard", {})
        assert "clip text" in json.dumps(payload(result))
        await until(lambda: any(r.event.tool == "agent-read-clipboard" for r in logged(api, AgentToolCalled)))



@async_test
async def test_describe_command_keeps_arguments_whose_types_resolved_only_at_registration() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-describe", {"command": "t-local"}))
        assert got["input_schema"]["properties"] == {"path": {"type": "string"}}
        ran = payload(await channel.call("agent-command-run", {"command": "t-local", "args": {"path": "p"}}))
        assert ran["outcome"] == "completed", ran


# --- unavailable Commands ---------------------------------------------------------------

MARKDOWN = BufferType("t-markdown", "Markdown", parent=TEXT)


def with_markdown_commands(api: UserApi) -> None:
    setup(api)
    api.register_buffer_type(MARKDOWN)
    register(api, command("t-md", applies_to=MARKDOWN)(lambda: None))
    # Not allowed by TEST_PERMISSIONS, so running it would ask the user.
    register(api, command("u-md", applies_to=MARKDOWN)(lambda: None))


def listed(got: Any) -> set[str]:
    return {c["name"] for c in got["commands"]}


@async_test
async def test_list_commands_hides_commands_unavailable_at_the_target_view() -> None:
    async with core(with_markdown_commands) as (api, d):
        channel = await attached(api, d)
        v = client(api).view
        assert "t-md" not in listed(payload(await channel.call("agent-commands-list", {"query": "t-"})))
        md = client(api).layout.open(api.buffers.create("md", type=MARKDOWN), beside=v, focus=False)
        got = payload(await channel.call("agent-commands-list", {"query": "t-", "view": md.id}))
        assert "t-md" in listed(got)


WALK = Activity("t-walk", "Walk")


def with_walk_command(api: UserApi) -> None:
    setup(api)
    api.register_activity(WALK)
    register(api, command("t-step", during=WALK)(lambda: None))


@async_test
async def test_list_commands_hides_commands_for_activities_not_running() -> None:
    async with core(with_walk_command) as (api, d):
        channel = await attached(api, d)
        assert "t-step" not in listed(payload(await channel.call("agent-commands-list", {"query": "t-"})))
        run = api.begin(WALK)
        assert "t-step" in listed(payload(await channel.call("agent-commands-list", {"query": "t-"})))
        run.close()
        got = payload(await channel.call("agent-commands-list", {"query": "t-", "unavailable": True}))
        assert {c["name"]: c for c in got["commands"]}["t-step"]["unavailable"]["rule"] == "inactive"


@async_test
async def test_list_commands_with_unavailable_also_lists_hidden_commands_with_their_rule() -> None:
    async with core(with_markdown_commands) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-commands-list", {"query": "t-", "unavailable": True}))
        by_name = {c["name"]: c for c in got["commands"]}
        assert by_name["t-md"]["unavailable"]["rule"] == "applies-to"
        assert by_name["t-add"]["unavailable"] is None


@async_test
async def test_describe_command_reports_why_a_command_is_unavailable() -> None:
    async with core(with_markdown_commands) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-describe", {"command": "t-md"}))
        assert got["unavailable"]["rule"] == "applies-to"
        assert got["unavailable"]["provenance"]["source"] == "user"
        assert payload(await channel.call("agent-command-describe", {"command": "t-add"}))["unavailable"] is None


@async_test
async def test_run_command_of_an_unavailable_command_fails_naming_the_rule_without_asking() -> None:
    async with core(with_markdown_commands) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-run", {"command": "u-md"}))
        assert got["outcome"] == "failed" and "applies-to" in str(got["error"])
        assert client(api).prompt.active is None
