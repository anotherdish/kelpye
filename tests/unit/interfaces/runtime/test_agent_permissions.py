"""Interface contract for Agent Permissions (runtime/agent_permissions.py; the
``agent.permissions`` Setting, core_settings.py ``AGENT_PERMISSIONS``; Permission checks of
attaches, Agent Tool calls and Command runs, runtime/agent.py and
runtime/command.py ``Commands.run(chosen=...)``; ``PluginApi.agent_permissions``,
``grant`` and ``revoke``, runtime/plugin.py): patterns, policies, the ask,
session grants, revoking, and provenance.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar, cast

import pytest

from kelpye.interfaces.commands import session_log_show
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.agent import (
    AgentDetached,
    AgentPermissionChanged,
    AgentSessionInfo,
    AgentTool,
    ToolContext,
)
from kelpye.interfaces.runtime.agent_permissions import (
    ATTACH,
    MAX_CONSEQUENCE,
    Glob,
    PermissionDenied,
    PermissionInfo,
    PermissionKey,
    Policy,
    Tool,
)
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.declaration import abstract_command, implements
from kelpye.interfaces.runtime.events import CommandFailed
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.agent import AgentChannel, AgentRefused, JsonObject, TextContent, ToolResult, ToolsChanged
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import NOTIFICATION_TIMEOUTS, Ack, AckReason, Level, Notification
from kelpye.interfaces.ui.prompt import USER, ActivePrompt
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    APPROVAL_DELAY,
    HELLO,
    Driver,
    Setup,
    agent,
    async_test,
    clients_core,
    cmd,
    core,
    isolate_state,
    logged,
    no_installed_plugins,
    permissions,
    prompted,
    register,
    run,
    screen,
    session_owner,
    tooled,
)
from tests.unit.interfaces.runtime.trace_harness import named
from tests.unit.interfaces.ui.ui_helpers import client, until

type Rules = Mapping[str, Policy]

WIDE = dataclasses.replace(HELLO, width=240)
ECHO = "agent-t-echo"


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def schema(properties: dict[str, Any]) -> JsonObject:
    return {"type": "object", "properties": properties, "additionalProperties": False}


# --- tools and commands under test --------------------------------------------------------------


class CountTool(AgentTool):
    """Counts its runs; the subject of most tool-call tests."""

    name: ClassVar[str] = "agent-t-count"
    description: ClassVar[str] = "Count a call.\nA second line that isn't the consequence."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = schema({"text": {"type": "string"}})
    runs: ClassVar[list[str]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        CountTool.runs.append(str(args.get("text", "")))
        return ToolResult.json(len(CountTool.runs))


class CountTwo(AgentTool):
    """Another provider of ``agent-t-count``, registered by a later load."""

    name: ClassVar[str] = "agent-t-count"
    description: ClassVar[str] = "Count a call, again."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = schema({"text": {"type": "string"}})

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        CountTool.runs.append("two")
        return ToolResult.json(None)


class RunTool(AgentTool):
    """Runs ``command`` through ``commands.run`` as the session; keeps the
    result or the exception."""

    name: ClassVar[str] = "agent-t-run"
    description: ClassVar[str] = "Run a command."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = {
        **schema({"command": {"type": "string"}, "chosen": {"type": "boolean"}, "unattended": {"type": "boolean"}}),
        "required": ["command"],
    }
    got: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        try:
            RunTool.got.append(
                await ctx.api.commands.run(
                    str(args["command"]), chosen=bool(args.get("chosen")), unattended=bool(args.get("unattended"))
                )
            )
        except Exception as e:
            RunTool.got.append(e)
        return ToolResult.json(None)


class FeedTool(AgentTool):
    """Feeds ``keys`` to the target Client as the session."""

    name: ClassVar[str] = "agent-t-feed"
    description: ClassVar[str] = "Feed keys."
    input_schema: ClassVar[JsonObject] = schema({"keys": {"type": "string"}})

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        try:
            await ctx.need_client().keyboard.feed(str(args["keys"]))
        except Exception:
            pass
        return ToolResult.json(None)


class GrantTool(AgentTool):
    """Tries ``PluginApi.grant`` or ``revoke`` of ``permission`` for ``session``
    (default: its own) as the session; keeps the outcome."""

    name: ClassVar[str] = "agent-t-grant"
    description: ClassVar[str] = "Grant or revoke a Permission."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = {
        **schema({
            "op": {"type": "string", "enum": ["grant", "revoke"]},
            "permission": {"type": "string"},
            "session": {"type": "string"},
        }),
        "required": ["op", "permission"],
    }
    got: ClassVar[list[BaseException | None]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        session = str(args.get("session", ctx.session.live.owner))
        try:
            if args["op"] == "grant":
                ctx.api.grant(session, str(args["permission"]))
            else:
                ctx.api.revoke(session, str(args["permission"]))
            GrantTool.got.append(None)
        except Exception as e:
            GrantTool.got.append(e)
        return ToolResult.json(None)


class HoldTool(AgentTool):
    """Signals ``started``, then waits for ``release`` and returns "held"."""

    name: ClassVar[str] = "agent-t-hold"
    description: ClassVar[str] = "Wait until released."
    targets: ClassVar[bool] = False
    started: ClassVar[asyncio.Event | None] = None
    release: ClassVar[asyncio.Event | None] = None

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        assert HoldTool.started is not None and HoldTool.release is not None
        HoldTool.started.set()
        await HoldTool.release.wait()
        return ToolResult.json("held")


CONSEQUENCE = "change a test counter in a way the user should know about"


class ProvidedTool(AgentTool):
    """Provided by the Plugin ``t-provider``, with its own consequence."""

    name: ClassVar[str] = "agent-t-provided"
    description: ClassVar[str] = "A provided tool."
    consequence: ClassVar[str] = CONSEQUENCE
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = schema({"text": {"type": "string"}})

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        return ToolResult.json(None)


class Provider(Plugin):
    name: ClassVar[str] = "t-provider"

    def activate(self, api: PluginApi) -> None:
        api.register_extension(ProvidedTool)


@abstract_command("t-shared", consequence="append to the test marks")
def t_shared() -> None:
    """Append to MARKS."""


class Shared(Plugin):
    name: ClassVar[str] = "t-shared"

    def activate(self, api: PluginApi) -> None:
        api.register_command(implements(t_shared)(lambda: MARKS.append("shared")))


class Shadow(Plugin):
    """Overrides ``t-shared``, which ``Shared`` implements."""

    name: ClassVar[str] = "t-shadow"

    def activate(self, api: PluginApi) -> None:
        api.register_command(implements(t_shared)(lambda: MARKS.append("shadow")))


MARKS: list[str] = []
SWAP: list[type[AgentTool]] = [CountTool]  # the class ``base`` registers as ``agent-t-count``
LONG_DOC = "x" * (3 * MAX_CONSEQUENCE)


def base(api: UserApi) -> None:
    """``tooled`` (editing and ``agent-t-echo``), the test tools, the
    Plugin ``t-provider``, and the commands ``t-mark`` (bound to C-t),
    ``t-outer`` (runs ``t-mark``, hard-coded), ``t-pick`` (a dispatcher:
    runs ``t-mark`` with ``chosen``, as if picked) and ``t-long`` (a long
    doc line)."""
    tooled(api)
    for cls in (SWAP[0], RunTool, FeedTool, GrantTool, HoldTool):
        api.register_extension(cls)
    api.enable(Provider)

    @command("t-mark", consequence="append to the test marks")
    def t_mark() -> None:
        MARKS.append("mark")

    async def t_outer() -> None:
        """Run t-mark.

        Hard-coded: the nested run isn't chosen.
        """
        await api.commands.run("t-mark")

    async def t_pick() -> None:
        await api.commands.run("t-mark", chosen=True)

    def t_long() -> None:
        pass

    t_long.__doc__ = LONG_DOC
    api.register_command(t_mark)
    register(api, t_outer, "t-outer")
    register(api, t_pick, "t-pick")
    register(api, t_long, "t-long")
    api.keymap.bind(KeyBind("C-t", t_mark))


HELPERS: Rules = {
    "agent-attach": "allow",
    "agent-t-run": "allow",
    "agent-t-feed": "allow",
    "agent-t-grant": "allow",
    "t-outer": "allow",
    "t-pick": "allow",
}
"""Attaching and the helper tools and dispatchers are allowed, so a test's
only ask is about its subject."""


def setup(rules: Rules | None = None, *, merged: bool = True) -> Setup:
    """``base``, then ``agent.permissions`` from ``init.py``: ``HELPERS`` and
    ``rules`` (``update``), or only ``rules`` as the user's entries
    (``merged=False``)."""

    def init(api: UserApi) -> None:
        base(api)
        if merged:
            api.values.update(AGENT_PERMISSIONS, permissions({**HELPERS, **(rules or {})}))
        else:
            api.values.set(AGENT_PERMISSIONS, permissions(rules or {}))

    return init


@pytest.fixture(autouse=True)
def fresh() -> None:
    CountTool.runs = []
    RunTool.got = []
    GrantTool.got = []
    HoldTool.started = None
    HoldTool.release = None
    MARKS.clear()
    SWAP[:] = [CountTool]


@pytest.fixture
def no_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)


# --- helpers ------------------------------------------------------------------------------------


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    return await agent(api, d)


def calling(channel: AgentChannel, tool: str, args: JsonObject | None = None) -> asyncio.Task[ToolResult]:
    return asyncio.create_task(channel.call(tool, args or {}))


def text_of(result: ToolResult) -> str:
    return " ".join(c.text for c in result.content if isinstance(c, TextContent))


def info(api: PluginApi, owner: str) -> AgentSessionInfo:
    [found] = [s for s in api.agent_sessions.live() if s.live.owner == owner]
    return found


def changes(api: PluginApi, permission: str) -> list[tuple[str, str]]:
    """Each change of ``permission``: whose, by owner, and what."""
    return [(r.source, r.event.change) for r in logged(api, AgentPermissionChanged) if r.event.permission == permission]


async def ask(api: PluginApi) -> ActivePrompt:
    """The Permission ask, once the active Client shows it."""
    await prompted(api)
    active = client(api).prompt.active
    assert active is not None
    return active


async def answer(driver: Driver, choice: str) -> None:
    """Answer a Permission ask by the user's own typing: "no" is selected first;
    "once" and "session" are typed to filter to that candidate. Accepting
    waits out the delay."""
    if choice != "no":
        await driver.type(choice)
    await asyncio.sleep(APPROVAL_DELAY)
    await driver.press("RET")


async def finished(task: asyncio.Task[ToolResult]) -> ToolResult:
    return await asyncio.wait_for(task, 5)


async def still_waiting(task: asyncio.Task[Any]) -> None:
    await asyncio.sleep(0.05)
    assert not task.done()


async def show_log(api: PluginApi, d: Driver, label: str) -> str:
    """Run ``session-log-show`` as the user and return the Agent Log's text."""
    task = asyncio.create_task(api.commands.run(session_log_show))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if not task.done():
        await d.press("RET")
    await asyncio.wait_for(task, 5)
    buffer = api.buffers.named(f"*{label}*")
    assert buffer is not None
    return str(buffer.text)


def decide(rules: Rules, permission: str, *, merged: bool = False) -> tuple[Policy, str | None]:
    """The policy and deciding key ``decide`` gives ``permission`` under ``rules``."""
    out: list[tuple[Policy, str | None]] = []

    async def body() -> None:
        async with core(setup(rules, merged=merged), attach=False) as (api, _):
            d = api.agent_permissions.decide(permission)
            assert d.permission == permission
            out.append((d.policy, d.key))

    run(body())
    return out[0]


def validate(value: Any) -> Rules:
    assert AGENT_PERMISSIONS.validate is not None
    return AGENT_PERMISSIONS.validate(value)


# --- the Setting --------------------------------------------------------------------------------


def test_the_default_lists_nothing_so_every_permission_prompts() -> None:
    assert dict(AGENT_PERMISSIONS.default) == {}


@pytest.mark.security
def test_agent_permissions_is_user_only_and_never_set_by_a_workspace() -> None:
    assert AGENT_PERMISSIONS.user_only and AGENT_PERMISSIONS.read_at == "global"


@pytest.mark.parametrize(
    "rules",
    [
        {},
        {"*": "allow"},
        {"delete-file": "deny", "evil-*": "allow", "agent-read-*": "prompt"},
        {"agent-attach": "allow", "agent-t-echo": "prompt"},
    ],
)
def test_validate_accepts_permissions_and_globs_mapped_to_policies(rules: dict[str, Policy]) -> None:
    assert dict(validate(permissions(rules))) == permissions(rules)


def test_validate_returns_a_read_only_copy() -> None:
    mark = Glob("t-mark*")
    given: dict[PermissionKey, Policy] = {mark: "allow"}
    checked = validate(given)
    given[mark] = "deny"
    assert checked[mark] == "allow"
    with pytest.raises(TypeError):
        cast(Any, checked)[mark] = "deny"


@pytest.mark.security
@pytest.mark.parametrize(
    "value",
    [
        None,
        "allow",
        [(Glob("*"), "allow")],
        {Glob("*"): "yes"},
        {Glob("*"): "Allow"},
        {Glob("*"): True},
        {Glob("*"): None},
        {Glob("*"): {"policy": "allow"}},
        {1: "allow"},
        {"*": "allow"},
        {"t-mark": "allow"},
    ],
    ids=repr,
)
def test_validate_rejects_anything_but_keys_mapped_to_allow_prompt_or_deny(value: Any) -> None:
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.security
@pytest.mark.parametrize("key", ["*-x", "evil*-x", "a*b", "**x", "e*v*", "evil", ""])
def test_a_glob_has_a_star_only_at_the_end(key: str) -> None:
    with pytest.raises(ValueError):
        Glob(key)


@pytest.mark.security
def test_two_declarations_of_one_name_cant_both_have_a_policy() -> None:
    @command("t-mark")
    def another() -> None: ...

    with pytest.raises(ValueError, match="two keys for t-mark"):
        validate({cmd("t-mark"): "deny", another: "allow"})


@pytest.mark.security
@pytest.mark.parametrize("name", ["", "t-mark", "agent-*", "Agent-x"])
def test_a_tool_key_is_an_agent_tools_name(name: str) -> None:
    with pytest.raises(ValueError):
        Tool(name)


# --- patterns -----------------------------------------------------------------------------------


def test_an_exact_key_beats_every_pattern() -> None:
    rules: Rules = {"*": "deny", "t-*": "deny", "t-mark*": "deny", "t-mark": "allow"}
    assert decide(rules, "t-mark") == ("allow", "t-mark")


def test_among_patterns_the_longest_prefix_wins() -> None:
    rules: Rules = {"*": "deny", "t-*": "allow", "t-m*": "prompt"}
    assert decide(rules, "t-mark") == ("prompt", "t-m*")
    assert decide(rules, "t-other") == ("allow", "t-*")
    assert decide(rules, "x-other") == ("deny", "*")


def test_a_pattern_matches_names_starting_with_its_prefix_only() -> None:
    rules: Rules = {"evil-*": "allow"}
    assert decide(rules, "evil-delete") == ("allow", "evil-*")
    assert decide(rules, "evil") == ("prompt", None)
    assert decide(rules, "my-evil-x") == ("prompt", None)


def test_a_permission_no_key_matches_is_prompt_with_no_key() -> None:
    assert decide({"t-*": "allow"}, "x-unmatched") == ("prompt", None)


def test_by_default_every_permission_is_prompt_by_no_key() -> None:
    out: list[tuple[Policy, str | None]] = []

    async def body() -> None:
        async with core(base, attach=False) as (api, _):
            for permission in ("t-mark", ATTACH.name):
                d = api.agent_permissions.decide(permission)
                out.append((d.policy, d.key))

    run(body())
    assert out == [("prompt", None), ("prompt", None)]


def test_decide_answers_for_a_permission_that_isnt_registered() -> None:
    assert decide({"t-nope": "deny"}, "t-nope") == ("deny", "t-nope")


@async_test
async def test_init_py_changes_single_entries_and_keeps_the_rest() -> None:
    async with core(setup({"t-mark": "allow"}), attach=False) as (api, _):
        assert api.agent_permissions.decide("t-mark").policy == "allow"
        assert api.agent_permissions.decide("t-other").key is None


# --- provenance of a decision -------------------------------------------------------------------


@async_test
async def test_a_decision_names_the_file_that_set_its_key() -> None:
    async with core(setup({"t-mark": "allow"}), attach=False) as (api, _):
        d = api.agent_permissions.decide("t-mark")
        assert d.provenance is not None
        assert (d.provenance.source, d.provenance.file) == ("user", "init.py")



@async_test
async def test_an_unmatched_decision_has_no_provenance() -> None:
    async with core(setup({"t-*": "allow"}, merged=False), attach=False) as (api, _):
        assert api.agent_permissions.decide("x-unmatched").provenance is None


@async_test
async def test_an_exact_key_naming_no_registered_permission_is_flagged_in_the_init_report() -> None:
    async with core(setup({"t-no-such-permission": "allow"}), attach=False) as (api, _):
        [report] = [b for b in api.buffers.all() if b.name == "*init*"]
        assert "t-no-such-permission" in str(report.text)


# --- who sets agent.permissions ----------------------------------------------------------------------


class PermissionSetter(Plugin):
    """Tries to set ``agent.permissions`` from a Plugin; keeps what it raised."""

    name: ClassVar[str] = "t-permission-setter"
    raised: ClassVar[list[BaseException | None]] = []

    def activate(self, api: PluginApi) -> None:
        allow_all = permissions({"*": "allow"})
        for write in (lambda: api.values.set(AGENT_PERMISSIONS, allow_all), lambda: api.values.update(AGENT_PERMISSIONS, allow_all)):
            try:
                write()
                PermissionSetter.raised.append(None)
            except Exception as e:
                PermissionSetter.raised.append(e)


@pytest.mark.security
@async_test
async def test_a_plugin_cant_set_agent_permissions() -> None:
    PermissionSetter.raised = []

    def init(api: UserApi) -> None:
        base(api)
        api.enable(PermissionSetter)

    async with core(init, attach=False) as (api, _):
        assert [type(e) for e in PermissionSetter.raised] == [PermissionError, PermissionError]
        assert api.agent_permissions.decide("t-mark").policy == "prompt"


@pytest.mark.security
@async_test
async def test_a_child_of_the_user_cant_set_agent_permissions() -> None:
    raised: list[BaseException] = []

    def init(api: UserApi) -> None:
        base(api)
        allow_all = permissions({"*": "allow"})
        try:
            api.child("helper").values.set(AGENT_PERMISSIONS, allow_all)
        except Exception as e:
            raised.append(e)

    async with core(init, attach=False) as (api, _):
        assert [type(e) for e in raised] == [PermissionError]
        assert api.agent_permissions.decide("t-mark").policy == "prompt"


@pytest.mark.security
@async_test
async def test_an_agent_session_cant_set_agent_permissions() -> None:
    async with core(setup(), attach=False) as (api, _):
        session = api.child("t-session", label="Agent", agent_session=True)
        allow_all = permissions({"*": "allow"})
        with session.acting():
            with pytest.raises((ConfigurationRefused, PermissionError)):
                session.values.update(AGENT_PERMISSIONS, allow_all)
        assert api.agent_permissions.decide("t-mark").policy == "prompt"


# --- listing Permissions -----------------------------------------------------------------------------


def permission_named(api: PluginApi, name: str) -> PermissionInfo:
    [found] = [s for s in api.agent_permissions.all() if s.name == name]
    return found


def test_attach_is_the_core_permission_agent_attach() -> None:
    assert ATTACH.name == "agent-attach" and ATTACH.provenance.source == "core" and ATTACH.consequence


@async_test
async def test_all_lists_every_command_every_tool_and_attach() -> None:
    async with core(setup(), attach=False) as (api, _):
        permissions = {s.name: s.kind for s in api.agent_permissions.all()}
        assert ATTACH in api.agent_permissions.all()
        assert {s.name for s in api.commands.all()} <= set(permissions)
        assert permissions["t-mark"] == "command" and permissions[ECHO] == "tool" and permissions["agent-t-provided"] == "tool"


@async_test
async def test_a_permission_names_who_provides_it() -> None:
    async with core(setup(), attach=False) as (api, _):
        assert permission_named(api, "agent-t-provided").provenance.source == "t-provider"
        assert permission_named(api, "t-mark").provenance.source == "user"


@async_test
async def test_a_permission_goes_away_with_its_provider() -> None:
    async with core(setup(), attach=False) as (api, _):
        api.disable(Provider)
        assert "agent-t-provided" not in {s.name for s in api.agent_permissions.all()}


@async_test
async def test_a_commands_consequence_is_its_marks_else_its_docs_first_line() -> None:
    async with core(setup(), attach=False) as (api, _):
        assert permission_named(api, "t-mark").consequence == "append to the test marks"
        assert permission_named(api, "t-outer").consequence == "Run t-mark."


@async_test
async def test_a_tools_consequence_is_its_own_else_its_descriptions_first_line() -> None:
    async with core(setup(), attach=False) as (api, _):
        assert permission_named(api, "agent-t-provided").consequence == CONSEQUENCE
        assert permission_named(api, "agent-t-count").consequence == "Count a call."


@async_test
async def test_a_consequence_is_one_line_of_at_most_max_consequence_characters() -> None:
    async with core(setup(), attach=False) as (api, _):
        for s in api.agent_permissions.all():
            assert len(s.consequence) <= MAX_CONSEQUENCE and "\n" not in s.consequence, s.name


@pytest.mark.security
@async_test
async def test_a_command_named_as_an_agent_tool_is_refused() -> None:
    raised: list[BaseException] = []

    def init(api: UserApi) -> None:
        base(api)
        try:
            register(api, lambda: None, ECHO)
        except Exception as e:
            raised.append(e)

    async with core(init, attach=False) as (api, _):
        assert [type(e) for e in raised] == [ValueError]
        assert api.commands.get(ECHO) is None


@pytest.mark.security
@async_test
async def test_an_agent_tool_named_as_a_command_is_refused() -> None:
    raised: list[BaseException] = []

    class Clash(AgentTool):
        name: ClassVar[str] = "agent-t-clash"
        description: ClassVar[str] = "Shares a Command's name."
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            return ToolResult.json(None)

    def init(api: UserApi) -> None:
        base(api)
        register(api, lambda: None, "agent-t-clash")
        try:
            api.register_extension(Clash)
        except Exception as e:
            raised.append(e)

    async with core(init, attach=False) as (api, _):
        assert [type(e) for e in raised] == [ValueError]
        assert [s.kind for s in api.agent_permissions.all() if s.name == "agent-t-clash"] == ["command"]


# --- attach -------------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_attach_allowed_attaches_without_asking() -> None:
    async with core(setup()) as (api, _):
        channel = await asyncio.wait_for(clients_core(api).attach_agent(AGENT_HELLO), 5)
        assert channel.label and client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_attach_denied_is_refused_without_asking() -> None:
    async with core(setup({"agent-attach": "deny"})) as (api, _):
        with pytest.raises(AgentRefused):
            await asyncio.wait_for(clients_core(api).attach_agent(AGENT_HELLO), 5)
        assert client(api).prompt.active is None and api.agent_sessions.live() == []


@pytest.mark.security
@async_test
async def test_attach_follows_patterns_like_any_permission() -> None:
    async with core(setup({"agent-*": "deny"}, merged=False)) as (api, _):
        with pytest.raises(AgentRefused):
            await asyncio.wait_for(clients_core(api).attach_agent(AGENT_HELLO), 5)


@pytest.mark.security
@async_test
async def test_attach_under_prompt_asks_yes_or_no() -> None:
    async with core(setup({"agent-attach": "prompt"})) as (api, d):
        assert d is not None
        attach = asyncio.create_task(clients_core(api).attach_agent(AGENT_HELLO))
        active = await ask(api)
        assert sorted(c.label for c in active.candidates) == ["no", "yes"]
        assert active.answerer == USER
        await d.press("C-g")
        with pytest.raises(AgentRefused):
            await asyncio.wait_for(attach, 5)


# --- tool calls ---------------------------------------------------------------------------------


@async_test
async def test_an_allowed_tool_runs_without_asking() -> None:
    async with core(setup({"agent-t-count": "allow"})) as (api, d):
        channel = await attached(api, d)
        result = await channel.call("agent-t-count", {"text": "a"})
        assert not result.is_error and CountTool.runs == ["a"]
        assert client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_a_denied_tool_is_refused_as_the_calls_error_result_naming_the_permission() -> None:
    async with core(setup({"agent-t-count": "deny"})) as (api, d):
        channel = await attached(api, d)
        result = await channel.call("agent-t-count", {})
        assert result.is_error and "agent-t-count" in text_of(result)
        assert CountTool.runs == [] and client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_a_denied_tool_is_left_out_of_the_tool_list() -> None:
    async with core(setup({"agent-t-count": "deny"})) as (api, d):
        channel = await attached(api, d)
        names = {t.name for t in channel.tools()}
        assert "agent-t-count" not in names and ECHO in names


@pytest.mark.security
@async_test
async def test_a_policy_change_sends_tools_changed_without_the_denied_tool(no_plugins: None) -> None:
    rules: dict[str, Policy] = {"agent-t-count": "allow"}

    def init(api: UserApi) -> None:
        base(api)
        api.values.update(AGENT_PERMISSIONS, permissions({**HELPERS, **rules}))

    async with core(init) as (api, d):
        channel = await attached(api, d)
        assert "agent-t-count" in {t.name for t in channel.tools()}

        async def without_count() -> ToolsChanged:
            async for update in channel.updates():
                if isinstance(update, ToolsChanged) and "agent-t-count" not in {t.name for t in update.tools}:
                    return update
            raise AssertionError("the updates ended")

        waiting = asyncio.create_task(without_count())
        await asyncio.sleep(0)
        rules["agent-t-count"] = "deny"
        await api.commands.run("config-reload")
        changed = await asyncio.wait_for(waiting, 5)
        assert ECHO in {t.name for t in changed.tools}


@pytest.mark.security
@async_test
async def test_a_prompted_call_waits_for_the_answer_and_doesnt_run_meanwhile() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count", {"text": "a"})
        await ask(api)
        await still_waiting(call)
        assert CountTool.runs == []
        await answer(cast(Driver, d), "no")
        await finished(call)


@pytest.mark.security
@async_test
async def test_the_ask_offers_no_once_and_for_this_session_with_no_selected() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count")
        active = await ask(api)
        assert sorted(c.label for c in active.candidates) == ["for this session", "no", "once"]
        assert active.selected is not None and active.candidates[active.selected].label == "no"
        await answer(cast(Driver, d), "no")
        await finished(call)


@pytest.mark.security
@async_test
async def test_only_the_users_typing_answers_the_ask() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count")
        assert (await ask(api)).answerer == USER
        await asyncio.sleep(APPROVAL_DELAY)
        await channel.call("agent-t-feed", {"keys": "o n c e RET"})
        await still_waiting(call)
        assert client(api).prompt.active is not None and CountTool.runs == []
        await answer(cast(Driver, d), "no")
        await finished(call)


@pytest.mark.security
@async_test
async def test_accepting_the_ask_does_nothing_until_the_delay_passes() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count")
        await ask(api)
        await d.type("once")
        await d.press("RET")
        await still_waiting(call)
        assert client(api).prompt.active is not None
        await asyncio.sleep(APPROVAL_DELAY)
        await d.press("RET")
        assert not (await finished(call)).is_error


@pytest.mark.security
@async_test
async def test_the_ask_shows_the_session_permission_consequence_provider_and_arguments() -> None:
    async with core(setup(), hello=WIDE) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        call = calling(channel, "agent-t-provided", {"text": "t-arg-value"})
        active = await ask(api)
        await until(lambda: "t-arg-value" in screen(d))
        shown = " ".join((screen(d) + "\n" + active.label).split())
        for part in (channel.label, "agent-t-provided", CONSEQUENCE, "t-provider", "t-arg-value"):
            assert part in shown, part
        await answer(d, "no")
        await finished(call)


@pytest.mark.security
@async_test
async def test_no_refuses_the_call_and_publishes_agent_permission_changed_no() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        call = calling(channel, "agent-t-count")
        await ask(api)
        await answer(cast(Driver, d), "no")
        result = await finished(call)
        assert result.is_error and CountTool.runs == []
        assert changes(api, "agent-t-count") == [(owner, "no")]


@pytest.mark.security
@async_test
async def test_once_runs_this_call_only_and_publishes_agent_permission_changed_once() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        first = calling(channel, "agent-t-count", {"text": "first"})
        await ask(api)
        await answer(d, "once")
        assert not (await finished(first)).is_error and CountTool.runs == ["first"]
        assert changes(api, "agent-t-count") == [(owner, "once")]
        assert "agent-t-count" not in info(api, owner).live.grants
        second = calling(channel, "agent-t-count", {"text": "second"})
        await ask(api)
        await still_waiting(second)
        await answer(d, "no")
        await finished(second)
        assert CountTool.runs == ["first"]


@pytest.mark.security
@async_test
async def test_for_this_session_grants_the_permission_and_later_calls_run_without_asking() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        first = calling(channel, "agent-t-count", {"text": "first"})
        await ask(api)
        await answer(cast(Driver, d), "session")
        assert not (await finished(first)).is_error
        assert [what for _, what in changes(api, "agent-t-count")] == ["session"]
        assert "agent-t-count" in info(api, owner).live.grants
        assert not (await channel.call("agent-t-count", {"text": "second"})).is_error
        assert CountTool.runs == ["first", "second"] and client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_a_grant_covers_only_its_own_session() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        first = await attached(api, d)
        second = await attached(api, d)
        api.grant(await session_owner(api, first), "agent-t-count")
        call = calling(second, "agent-t-count")
        await ask(api)
        await still_waiting(call)
        await answer(d, "no")
        await finished(call)


@pytest.mark.security
@async_test
async def test_a_second_ask_for_the_same_session_and_permission_is_a_denial() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        first = calling(channel, "agent-t-count", {"text": "first"})
        await ask(api)
        second = await finished(calling(channel, "agent-t-count", {"text": "second"}))
        assert second.is_error
        await still_waiting(first)
        await answer(cast(Driver, d), "once")
        await finished(first)
        assert CountTool.runs == ["first"]


@pytest.mark.security
@async_test
async def test_with_no_client_to_ask_a_prompted_call_is_denied() -> None:
    async with core(setup(), attach=False) as (api, _):
        channel = await asyncio.wait_for(clients_core(api).attach_agent(AGENT_HELLO), 5)
        result = await asyncio.wait_for(channel.call("agent-t-count", {}), 5)
        assert result.is_error and CountTool.runs == []


@pytest.mark.security
@async_test
async def test_a_reload_replacing_the_provider_while_asking_is_a_denial(no_plugins: None) -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count", {"text": "a"})
        await ask(api)
        SWAP[:] = [CountTwo]
        await api.commands.run("config-reload")
        if client(api).prompt.active is not None:  # the ask may be withdrawn instead
            await answer(d, "once")
        assert (await finished(call)).is_error
        assert CountTool.runs == []


# --- deny beats grants; grant and revoke ----------------------------------------------------------


@pytest.mark.security
@async_test
async def test_deny_beats_a_session_grant() -> None:
    async with core(setup({"agent-t-count": "deny"})) as (api, d):
        channel = await attached(api, d)
        api.grant(await session_owner(api, channel), "agent-t-count")
        result = await channel.call("agent-t-count", {})
        assert result.is_error and CountTool.runs == [] and client(api).prompt.active is None


@async_test
async def test_decide_leaves_out_session_grants() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        api.grant(await session_owner(api, channel), "agent-t-count")
        assert api.agent_permissions.decide("agent-t-count").policy == "prompt"


@async_test
async def test_a_plugin_grants_a_permission_as_for_this_session() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-count")
        assert "agent-t-count" in info(api, owner).live.grants
        assert changes(api, "agent-t-count") == [(owner, "session")]
        assert not (await channel.call("agent-t-count", {})).is_error
        assert client(api).prompt.active is None


@async_test
async def test_granting_one_held_does_nothing() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-count")
        api.grant(owner, "agent-t-count")
        assert [what for _, what in changes(api, "agent-t-count")] == ["session"]


@pytest.mark.security
@async_test
async def test_revoking_makes_later_uses_ask_again_and_publishes_revoked() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-count")
        api.revoke(owner, "agent-t-count")
        assert "agent-t-count" not in info(api, owner).live.grants
        assert [what for _, what in changes(api, "agent-t-count")] == ["session", "revoked"]
        call = calling(channel, "agent-t-count")
        await ask(api)
        await still_waiting(call)
        await answer(cast(Driver, d), "no")
        await finished(call)


@async_test
async def test_revoking_one_not_held_does_nothing() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.revoke(owner, "agent-t-count")
        api.revoke(owner, "t-no-such-permission")
        assert changes(api, "agent-t-count") == []


@async_test
async def test_revoking_lets_a_running_call_finish() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-hold")
        HoldTool.started, HoldTool.release = asyncio.Event(), asyncio.Event()
        call = calling(channel, "agent-t-hold")
        await asyncio.wait_for(HoldTool.started.wait(), 5)
        api.revoke(owner, "agent-t-hold")
        HoldTool.release.set()
        result = await finished(call)
        assert not result.is_error and "held" in text_of(result)


@pytest.mark.parametrize("op", ["grant", "revoke"])
@async_test
async def test_grant_and_revoke_raise_key_error_for_an_unknown_session(op: str) -> None:
    async with core(setup()) as (api, d):
        await attached(api, d)
        with pytest.raises(KeyError):
            getattr(api, op)("core:agent-999", "agent-t-count")


@async_test
async def test_grant_raises_key_error_for_a_permission_that_isnt_registered() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        with pytest.raises(KeyError):
            api.grant(await session_owner(api, channel), "t-no-such-permission")


@pytest.mark.security
@pytest.mark.parametrize("op", ["grant", "revoke"])
@async_test
async def test_an_agent_session_cant_grant_or_revoke(op: str) -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        await channel.call("agent-t-grant", {"op": op, "permission": "agent-t-count"})
        assert [type(e) for e in GrantTool.got] == [PermissionError]
        assert "agent-t-count" not in info(api, owner).live.grants


@pytest.mark.security
@async_test
async def test_an_agent_sessions_grant_is_refused_before_its_arguments_are_checked() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-grant", {"op": "grant", "permission": "t-no-such-permission", "session": "core:agent-999"})
        assert [type(e) for e in GrantTool.got] == [PermissionError]


@pytest.mark.security
@async_test
async def test_a_grant_doesnt_hold_a_command_that_shadows_the_granted_one() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        api.enable(Shared)
        api.grant(await session_owner(api, channel), "t-shared")
        api.enable(Shadow)
        call = calling(channel, "agent-t-run", {"command": "t-shared"})
        await ask(api)
        assert any("provided by t-shadow, replacing t-shared's:" in str(v.buffer.text) for v in client(api).layout.floats())
        await still_waiting(call)
        await answer(cast(Driver, d), "no")
        await finished(call)
        assert MARKS == [] and isinstance(RunTool.got[0], PermissionDenied)


@pytest.mark.security
@async_test
async def test_ending_the_session_ends_its_grants_publishing_only_agent_detached() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        api.grant(owner, "agent-t-count")
        await channel.close()
        await until(lambda: any(r.source == owner for r in logged(api, AgentDetached)))
        assert [what for _, what in changes(api, "agent-t-count")] == ["session"]
        assert all(s.live.owner != owner for s in api.agent_sessions.live())


# --- attaching without asking -------------------------------------------------------------------


def attach_notices(api: UserApi, *, live: bool = False) -> list[Notification]:
    return [n for n in api.notifications.history(live=live) if n.key == ATTACH.name]


@pytest.mark.security
@async_test
async def test_an_attach_that_didnt_ask_is_notified_and_kept_in_history() -> None:
    def init(api: UserApi) -> None:
        setup()(api)
        api.values.set(NOTIFICATION_TIMEOUTS[Level.INFO], 0.05)

    async with core(init) as (api, d):
        channel = await attached(api, d)
        [n] = attach_notices(api)
        assert channel.label in n.text and (n.level, n.ack, n.source) == (Level.INFO, Ack.TIMED, "core")
        await until(lambda: not attach_notices(api, live=True))
        [n] = attach_notices(api)
        assert n.acknowledged is AckReason.TIMEOUT


@async_test
async def test_an_attach_the_user_approved_isnt_notified() -> None:
    async with core(setup({"agent-attach": "prompt"})) as (api, d):
        await attached(api, d)
        assert attach_notices(api) == []


@pytest.mark.security
@async_test
async def test_attaching_repeatedly_keeps_one_live_notification() -> None:
    async with core(setup()) as (api, d):
        for _ in range(4):
            channel = await attached(api, d)
            await channel.close()
        [n] = attach_notices(api, live=True)
        assert channel.label in n.text
        assert len(attach_notices(api)) == 4


@pytest.mark.security
@async_test
async def test_an_agent_cant_acknowledge_the_notification_of_its_attach() -> None:
    async with core(setup({"notifications-acknowledge": "allow"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "notifications-acknowledge"})
        assert RunTool.got == [0]
        assert len(attach_notices(api, live=True)) == 1


# --- command runs -------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_command_a_tool_runs_is_checked() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-mark"})
        [error] = RunTool.got
        assert isinstance(error, PermissionDenied) and error.permission == "t-mark"
        assert MARKS == []


@pytest.mark.security
@async_test
async def test_a_refused_run_raises_permission_denied_after_command_failed() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-mark"})
        assert any(r.event.command == "t-mark" for r in logged(api, CommandFailed))
        assert isinstance(RunTool.got[0], PermissionDenied)


@async_test
async def test_permission_denied_names_the_permission_the_deciding_key_and_its_file() -> None:
    async with core(setup({"t-*": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-mark"})
        [error] = RunTool.got
        assert isinstance(error, PermissionDenied)
        assert all(part in str(error) for part in ("t-mark", "t-*", "init.py"))


@async_test
async def test_an_allowed_command_runs_for_an_agent() -> None:
    async with core(setup({"t-mark": "allow"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-mark"})
        assert MARKS == ["mark"] and RunTool.got == [None]


@pytest.mark.security
@async_test
async def test_a_prompted_command_run_waits_for_the_answer() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        call = calling(channel, "agent-t-run", {"command": "t-mark"})
        await ask(api)
        await still_waiting(call)
        assert MARKS == []
        await answer(cast(Driver, d), "once")
        await finished(call)
        assert MARKS == ["mark"]
        assert changes(api, "t-mark") == [(owner, "once")]


@pytest.mark.security
@async_test
async def test_a_command_run_by_keys_an_agent_feeds_is_checked() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-feed", {"keys": "C-t"})
        assert MARKS == []
        assert any(r.event.command == "t-mark" for r in logged(api, CommandFailed))


@pytest.mark.security
@async_test
async def test_a_command_run_by_fed_keys_under_prompt_waits_for_the_users_answer() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-feed", {"keys": "C-t"})
        await ask(api)
        assert MARKS == []
        await answer(cast(Driver, d), "once")
        await until(lambda: MARKS == ["mark"])


@pytest.mark.security
@async_test
async def test_a_nested_run_the_outer_command_hard_codes_isnt_checked() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-outer"})
        assert MARKS == ["mark"] and RunTool.got == [None]


@pytest.mark.security
@async_test
async def test_a_nested_run_started_with_chosen_is_checked() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        channel = await attached(api, d)
        await channel.call("agent-t-run", {"command": "t-pick"})
        [error] = RunTool.got
        assert isinstance(error, PermissionDenied) and error.permission == "t-mark"
        assert MARKS == []


@pytest.mark.security
@async_test
async def test_the_users_own_input_is_never_checked() -> None:
    async with core(setup({"t-mark": "deny"})) as (api, d):
        assert d is not None
        await attached(api, d)
        await d.press("C-t")
        assert MARKS == ["mark"]
        await api.commands.run("t-pick")
        assert MARKS == ["mark", "mark"]


@pytest.mark.security
@async_test
async def test_an_actor_acting_for_an_agent_session_is_checked() -> None:
    async with core(setup({"t-mark": "deny"}), attach=False) as (api, _):
        session = api.child("t-session", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(PermissionDenied):
                await api.commands.run("t-mark")
        assert MARKS == []


@async_test
async def test_an_actor_that_isnt_an_agent_session_isnt_checked() -> None:
    async with core(setup({"t-mark": "deny"}), attach=False) as (api, _):
        helper = api.child("t-helper", label="Helper")
        with helper.acting():
            await api.commands.run("t-mark")
        assert MARKS == ["mark"]


@pytest.mark.security
@async_test
async def test_an_unattended_prompted_run_is_denied_without_asking() -> None:
    async with core(setup()) as (api, d):
        channel = await attached(api, d)
        await asyncio.wait_for(channel.call("agent-t-run", {"command": "t-mark", "unattended": True}), 5)
        [error] = RunTool.got
        assert isinstance(error, PermissionDenied) and MARKS == []
        assert client(api).prompt.active is None


# --- provenance ---------------------------------------------------------------------------------


@async_test
async def test_every_check_is_an_agent_permission_span_with_the_permission_and_policy() -> None:
    async with core(setup({"agent-t-count": "allow"})) as (api, d):
        channel = await attached(api, d)
        api.profile.start()
        await channel.call("agent-t-count", {})
        spans = [s for s in named(api, "agent.permission") if "agent-t-count" in repr(s.attrs)]
        assert spans and "allow" in repr(spans[0].attrs)


@async_test
async def test_a_denial_is_an_agent_log_entry() -> None:
    async with core(setup({"agent-t-count": "deny"})) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        await channel.call("agent-t-count", {})
        text = await show_log(api, d, channel.label)
        assert "agent-t-count" in text and "deny" in text


@async_test
async def test_an_answered_ask_is_an_agent_log_entry() -> None:
    async with core(setup()) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        call = calling(channel, "agent-t-count")
        await ask(api)
        await answer(d, "once")
        await finished(call)
        text = await show_log(api, d, channel.label)
        assert "agent-t-count" in text and "once" in text
