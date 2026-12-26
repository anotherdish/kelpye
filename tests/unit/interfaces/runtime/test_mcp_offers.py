"""MCP servers Plugins offer launched agents, and restarting agents to change
what they have (``runtime/agent_sessions.py``)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.commands import session_restart
from kelpye.interfaces.config.settings import ConfigurationRefused, Setting
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.agent_sessions import (
    AgentSessionInfo,
    McpOffer,
    McpServer,
    McpUnavailable,
    Notice,
    Prompt,
    SessionBusy,
    SessionId,
    SessionState,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.agent import JsonObject, TextContent, ToolResult
from tests.unit.fakes.acp_agent import CallKelpye, Hang, Say, Script
from tests.unit.interfaces.harness import async_test, core, no_installed_plugins
from tests.unit.interfaces.runtime.sessions_harness import CWD, SERVER, Sessions, sessions_core
from tests.unit.interfaces.ui.ui_helpers import until

GATE: Setting[bool] = Setting("t.mcp", bool, False, "A gate.", read_at="global", user_only=True)


def offer(server: Callable[[], McpServer] = lambda: McpServer("t", "/bin/t", ("x",)), name: str = "t") -> McpOffer:
    return McpOffer(name, GATE, "lets agents t", server)


class offering:
    """An ``init.py`` that makes an offer, its gate ``on``."""

    def __init__(self, o: McpOffer | None = None, *, on: bool = True) -> None:
        self.offer, self.on = o or offer(), on

    def __call__(self, api: UserApi) -> None:
        api.declare_setting(GATE)
        api.offer_mcp_server(self.offer)
        api.values.set(GATE, self.on)

    async def turn(self, t: Sessions, on: bool) -> None:
        """The user edits it, and reloads."""
        self.on = on
        await t.api.commands.run("config-reload")


def handed(t: Sessions) -> list[str]:
    """The MCP servers the newest agent process was last given."""
    return [e.name for e in list(t.agent.mcp.values())[-1]]


def has(info: AgentSessionInfo | None) -> tuple[str, ...]:
    assert info is not None
    return info.need_conversation().mcp_servers


def notices(t: Sessions, id: SessionId) -> str:
    got = t.sessions.read(id)
    assert got is not None
    return "\n".join(e.body.text for e in got.entries if isinstance(e.body, Notice))


async def say(t: Sessions, id: SessionId) -> None:
    await t.sessions.submit(id, Prompt.plain("hi"), cause=None)
    await t.until_state(id, SessionState.IDLE)


# --- declarations -------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("gate", [
    Setting("t.a", bool, False, "", read_at="global"),
    Setting("t.b", bool, True, "", read_at="global", user_only=True),
    Setting("t.c", bool, False, "", read_at="view", user_only=True),
    Setting("t.d", str, "", "", read_at="global", user_only=True),
], ids=lambda s: s.name)
def test_a_gate_only_the_user_can_open_is_required(gate: Setting[Any]) -> None:
    with pytest.raises(ValueError, match="can't turn on"):
        McpOffer("t", gate, "x", lambda: McpServer("t", "/bin/t", ()))


@pytest.mark.security
def test_names_consequences_and_commands_are_checked() -> None:
    for make in (lambda: offer(name="kelpye"), lambda: offer(name="No Spaces"),
                 lambda: McpOffer("t", GATE, "", lambda: McpServer("t", "/bin/t", ())),
                 lambda: McpServer("t", "t", ())):
        with pytest.raises(ValueError):
            make()


@async_test
async def test_an_offer_needs_a_declared_gate_and_a_free_name_and_can_be_withdrawn() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.offer_mcp_server(offer())
        api.declare_setting(GATE)
        first = api.offer_mcp_server(offer())
        with pytest.raises(ValueError, match="already"):
            api.offer_mcp_server(offer())
        first.cancel()
        api.offer_mcp_server(offer())


# --- launching ------------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("on", [False, True])
@async_test
async def test_an_agent_is_handed_an_offered_server_only_while_its_gate_is_on(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, on: bool) -> None:
    async with sessions_core(monkeypatch, tmp_path, setup=offering(on=on)) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        assert handed(t) == (["kelpye", "t"] if on else ["kelpye"])
        assert has(info) == (("t",) if on else ())
        assert t.sessions.outdated() == []


@pytest.mark.parametrize("error", [McpUnavailable("t-why"), RuntimeError("t-why")])
@async_test
async def test_one_that_cant_be_used_never_blocks_the_launch_and_says_why(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception) -> None:
    def server() -> McpServer:
        raise error

    async with sessions_core(monkeypatch, tmp_path, setup=offering(offer(server))) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        assert info.state is SessionState.IDLE and handed(t) == ["kelpye"] and has(info) == ()
        assert "t-why" in notices(t, info.id)
        assert t.sessions.outdated() == []  # a restart would change nothing


@pytest.mark.security
@async_test
async def test_an_agent_on_another_host_gets_none_and_is_told(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    box = HostId("box")
    async with sessions_core(monkeypatch, tmp_path, host=box, setup=offering()) as t:
        info = await t.sessions.start(SERVER, directory=Location(box, PurePosixPath("/ws")))
        assert handed(t) == [] and has(info) == ()
        assert "t isn't available" in notices(t, info.id) and t.sessions.outdated() == []


@async_test
async def test_disabling_the_plugin_withdraws_its_offer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class Offering(Plugin):
        name: ClassVar[str] = "t"

        def activate(self, api: PluginApi) -> None:
            api.declare_setting(GATE)
            api.offer_mcp_server(offer())

    def setup(api: UserApi) -> None:
        api.enable(Offering)
        api.values.set(GATE, True)

    async with sessions_core(monkeypatch, tmp_path, setup=setup) as t:
        await t.sessions.start(SERVER, directory=CWD)
        assert handed(t) == ["kelpye", "t"]
        t.api.disable(Offering)
        await t.sessions.start(SERVER, directory=CWD)
        assert handed(t) == ["kelpye"]


# --- restarting ------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_turning_it_off_leaves_a_running_agent_with_it_until_restarted_and_says_so(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_installed_plugins(monkeypatch)
    init = offering()
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True), setup=init) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        await say(t, info.id)
        await init.turn(t, False)
        assert [i.id for i in t.sessions.outdated()] == [info.id] and has(t.sessions.get(info.id)) == ("t",)
        await until(lambda: any(info.label in str(n.body) and "can still use t" in str(n.body)
                                for n in t.api.core.notifications.history(live=True)))
        [after] = await t.sessions.restart(info.id)
        assert t.agents[0].process is not None and t.agents[0].process.killed and len(t.agents) == 2
        assert handed(t) == ["kelpye"] and has(after) == () and t.sessions.outdated() == []


@async_test
async def test_a_restarted_agent_goes_on_where_it_was(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_installed_plugins(monkeypatch)
    init = offering(on=False)
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True), setup=init) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        assert info.live is not None
        t.api.grant(info.live.owner, "acp-edit")
        await say(t, info.id)
        await init.turn(t, True)
        [after] = await t.sessions.restart(info.id)
        assert after.live is not None and after.live.owner == info.live.owner and "acp-edit" in after.live.grants
        assert after.need_conversation().turns == 1 and after.need_conversation().acp_sessions == ("s1",)
        assert t.agent.seen["resume"] and not t.agent.seen["new"] and handed(t) == ["kelpye", "t"]


@async_test
async def test_one_never_sent_a_message_starts_anew(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True), setup=offering()) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        [after] = await t.sessions.restart(info.id)
        assert t.agent.seen["new"] and not t.agent.seen["resume"]  # agents don't keep an empty session
        assert after.state is SessionState.IDLE and len(after.need_conversation().acp_sessions) == 1


@async_test
async def test_sessions_sharing_a_process_restart_together_or_not_at_all(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True, turns=[[Hang()], [Say("ok")]]),
                             setup=offering()) as t:
        one = await t.sessions.start(SERVER, directory=CWD)
        two = await t.sessions.start(SERVER, directory=CWD)
        await t.sessions.submit(two.id, Prompt.plain("hi"), cause=None)
        with pytest.raises(SessionBusy) as busy:
            await t.sessions.restart(one.id)
        assert [i.id for i in busy.value.sessions] == [two.id] and len(t.agents) == 1 and not t.process.killed
        t.sessions.cancel(two.id)
        await t.until_state(two.id, SessionState.IDLE)
        assert {i.id for i in await t.sessions.restart(one.id)} == {one.id, two.id} and len(t.agents) == 2


@async_test
async def test_the_command_restarts_what_is_out_of_date_and_leaves_the_busy(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_installed_plugins(monkeypatch)
    init = offering()
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True, turns=[[Hang()], [Say("ok")]]),
                             setup=init) as t:
        run = t.api.commands.run
        info = await t.sessions.start(SERVER, directory=CWD)
        assert "up to date" in str(await run(session_restart))
        await t.sessions.submit(info.id, Prompt.plain("hi"), cause=None)
        await init.turn(t, False)
        left = str(await run(session_restart))
        assert f"Left {info.label}" in left and len(t.agents) == 1
        t.sessions.cancel(info.id)
        await t.until_state(info.id, SessionState.IDLE)
        assert str(await run(session_restart)) == f"Restarted {info.label}."
        with pytest.raises(ValueError):
            await run(session_restart.with_args(session="nope"))


class RestartTool(AgentTool):
    name: ClassVar[str] = "agent-t-restart"
    description: ClassVar[str] = "Try to change what agents have."
    input_schema: ClassVar[JsonObject] = {"type": "object", "properties": {}, "additionalProperties": False}
    refused: ClassVar[list[str]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        [me] = ctx.api.agent_sessions.live()

        async def offering() -> None:
            ctx.api.offer_mcp_server(offer(name="mine"))

        for what, attempt in (("restart", ctx.api.agent_sessions.restart(me.id)),
                              ("command", ctx.api.commands.run(session_restart)), ("offer", offering())):
            try:
                await attempt
            except (PermissionError, ConfigurationRefused):
                self.refused.append(what)
        return ToolResult((TextContent("done"),))


@pytest.mark.security
@async_test
async def test_an_agent_can_neither_restart_nor_offer_even_when_allowed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    RestartTool.refused = []

    def setup(api: UserApi) -> None:
        offering()(api)
        api.register_extension(RestartTool)

    async with sessions_core(monkeypatch, tmp_path, Script(turns=[[CallKelpye("agent-t-restart")]]), setup=setup,
                             permissions={"session-restart": "allow"}) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        await say(t, info.id)
        assert RestartTool.refused == ["restart", "command", "offer"] and len(t.agents) == 1


def test_agents_are_denied_the_restart_by_default() -> None:
    assert CORE_AGENT_PERMISSIONS[session_restart] == "deny"


@async_test
async def test_stopping_during_a_restart_leaves_it_stopped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with sessions_core(monkeypatch, tmp_path, Script(resume=True), setup=offering()) as t:
        info = await t.sessions.start(SERVER, directory=CWD)
        await say(t, info.id)
        restart = asyncio.create_task(t.sessions.restart(info.id))
        await asyncio.sleep(0)
        await t.sessions.stop(info.id)
        await asyncio.gather(restart, return_exceptions=True)
        got = t.sessions.get(info.id)
        assert got is not None and got.live is None and got.state is SessionState.ENDED
