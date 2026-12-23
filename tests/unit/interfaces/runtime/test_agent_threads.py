"""``AgentThreads`` (runtime/agent_threads.py): Threads with launched agents,
driven end to end through the ACP SDK against a scripted agent."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import pytest
from acp import schema

from kelpye.interfaces.commands import session_stop
from kelpye.interfaces.core_settings import AGENT_KEEP_THREADS, AGENT_SERVERS
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.hosts.workspace import TrustChoice, TrustSource
from kelpye.interfaces.runtime.agent import (
    AgentAttached,
    AgentDetached,
    AgentTool,
    AgentToolCalled,
    DetachReason,
    ToolContext,
    TurnEnded,
    TurnStarted,
)
from kelpye.interfaces.runtime.agent_threads import (
    MAX_QUEUED,
    AgentMessage,
    AgentServer,
    CantGoBack,
    LaunchRefusal,
    LaunchRefused,
    Notice,
    PermissionAsk,
    PermissionOutcome,
    Prompt,
    PromptId,
    QueueFull,
    StopReason,
    ThreadCommand,
    ThreadId,
    ThreadState,
    ThreadUpdate,
    ToolCall,
    ToolKind,
    ToolStatus,
    TurnId,
    Usage,
    UserMessage,
    on_path,
    path_to,
)
from kelpye.interfaces.runtime.content import LinkPart, ResourcePart, TextPart
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import TOKEN_ENV, AgentHello, AgentRefused, JsonObject, Peer, ToolResult
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from tests.unit.fakes.acp_agent import (
    Ask,
    CallKelpye,
    Commands,
    Crash,
    Hang,
    Plan,
    Say,
    Script,
    Steered,
    Think,
    Title,
    Tool,
    Used,
)
from tests.unit.fakes.hosts import Link
from tests.unit.interfaces.harness import APPROVAL_DELAY, Driver, async_test, logged, no_installed_plugins
from tests.unit.interfaces.runtime.threads_harness import CWD, SERVER, SOCKET, Threads, threads_core
from tests.unit.interfaces.ui.ui_helpers import client, until


def entries_of(t: Threads, id: ThreadId) -> list[Any]:
    got = t.threads.get(id)
    assert got is not None
    return [e.body for e in got.entries]


async def turn_ended(t: Threads, count: int = 1) -> list[TurnEnded]:
    await until(lambda: len(logged(t.api, TurnEnded)) >= count)
    return [r.event for r in logged(t.api, TurnEnded)]


async def run_turn(t: Threads, id: ThreadId, text: str = "hi") -> TurnEnded:
    before = len(logged(t.api, TurnEnded))
    await t.threads.submit(id, Prompt.plain(text), cause=None)
    return (await turn_ended(t, before + 1))[-1]


def token_of(entry: schema.McpServerStdio) -> bytes:
    return bytes.fromhex({e.name: e.value for e in entry.env}[TOKEN_ENV])


async def answer(driver: Driver, choice: str) -> None:
    """Type ``choice`` into the Permission ask as the user and accept it."""
    await driver.type(choice)
    await asyncio.sleep(APPROVAL_DELAY)
    await driver.press("RET")


# --- starting ------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_start_offers_no_client_capabilities_and_exactly_one_kelpye_bridge(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        [caps] = t.agent.seen["initialize"]
        assert caps.terminal is False and caps.fs.read_text_file is False and caps.fs.write_text_file is False
        [(cwd, servers)] = t.agent.seen["new"]
        assert cwd == "/ws"
        [entry] = servers
        assert isinstance(entry, schema.McpServerStdio) and entry.name == "kelpye"
        assert os.path.isabs(entry.command) and str(SOCKET) in entry.args
        token = {e.name: e.value for e in entry.env}[TOKEN_ENV]
        assert all(token not in a for a in (entry.command, *entry.args))
        [session] = [s for s in t.api.agent_sessions() if s.thread == info.id]
        assert session.server == SERVER and session.owner == info.session and session.label == info.label
        assert info.state is ThreadState.IDLE and info.acp_sessions == ("s1",)
        assert [i.id for i in t.threads.threads()] == [info.id] and t.threads.servers() == [SERVER]


@async_test
async def test_an_unknown_server_is_refused_without_a_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        with pytest.raises(LaunchRefused) as e:
            await t.threads.start("nope", cwd=CWD)
        assert e.value.reason is LaunchRefusal.UNKNOWN_SERVER and not t.threads.threads()


@pytest.mark.security
@async_test
async def test_path_inside_an_untrusted_workspace_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def inside_first(api: UserApi) -> None:
        api.values.set(AGENT_SERVERS, {SERVER: AgentServer(("fake-acp",), {"PATH": "/ws/bin:/usr/bin"})})

    async with threads_core(monkeypatch, tmp_path, setup=inside_first) as t:
        t.install("/ws/bin/fake-acp")
        await t.api.core.workspaces.open(CWD)
        info = await t.threads.start(SERVER, cwd=CWD)
        assert info.state is ThreadState.IDLE and t.host.spawned[-1][0][0] == "/usr/bin/fake-acp"
        assert not any(isinstance(b, Notice) and "inside" in b.text for b in entries_of(t, info.id))


async def linked_inside(t: Threads) -> None:
    """``fake-acp`` on PATH is a link to a program inside the untrusted Workspace ``CWD``."""
    t.install("/ws/bin/fake-acp")
    t.host.tree[PurePosixPath("/usr/bin/fake-acp")] = Link("/ws/bin/fake-acp")
    await t.api.core.workspaces.open(CWD)


async def answer_trust(t: Threads, choice: TrustChoice) -> str:
    """Answer the trust question as the user; its label."""
    prompt = client(t.api).prompt
    await until(lambda: prompt.active is not None)
    active = prompt.active
    assert active is not None and t.driver is not None
    prompt.select([c.value for c in active.candidates].index(choice))
    await t.driver.press("RET")
    return active.label


@pytest.mark.security
@async_test
async def test_a_program_inside_an_untrusted_workspace_asks_naming_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        await linked_inside(t)
        start = asyncio.ensure_future(t.threads.start(SERVER, cwd=CWD))
        label = await answer_trust(t, TrustChoice.START)
        assert SERVER in label and "/ws" in label and "/ws/bin/fake-acp" in label and "inside" in label
        info = await asyncio.wait_for(start, 2)
        assert info.state is ThreadState.IDLE and len(t.agents) == 1
        assert t.api.workspaces.trust_of(CWD) is None  # this time only


@pytest.mark.security
@async_test
async def test_declining_refuses_the_launch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        await linked_inside(t)
        start = asyncio.ensure_future(t.threads.start(SERVER, cwd=CWD))
        await answer_trust(t, TrustChoice.DONT)
        with pytest.raises(LaunchRefused) as e:
            await asyncio.wait_for(start, 2)
        assert e.value.reason is LaunchRefusal.UNTRUSTED_DECLINED and "/ws/bin/fake-acp" in e.value.detail
        assert not t.agents and t.host.spawned == []


@pytest.mark.security
@async_test
async def test_with_no_client_to_ask_the_launch_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, attach=False) as t:
        await linked_inside(t)
        with pytest.raises(LaunchRefused) as e:
            await t.threads.start(SERVER, cwd=CWD)
        assert e.value.reason is LaunchRefusal.NO_CLIENT_TO_ASK and not t.agents


@pytest.mark.security
@async_test
async def test_trusting_saves_the_workspace_and_launches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        await linked_inside(t)
        start = asyncio.ensure_future(t.threads.start(SERVER, cwd=CWD))
        await answer_trust(t, TrustChoice.TRUST)
        assert (await asyncio.wait_for(start, 2)).state is ThreadState.IDLE
        record = t.api.workspaces.trust_of(CWD)
        assert record is not None and (record.root, record.source) == (CWD, TrustSource.PROMPT)


@pytest.mark.security
@async_test
async def test_in_a_trusted_workspace_it_launches_without_asking(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        await linked_inside(t)
        await t.api.workspaces.trust(CWD, TrustSource.COMMAND)
        info = await t.threads.start(SERVER, cwd=CWD)
        assert info.state is ThreadState.IDLE and client(t.api).prompt.active is None


@pytest.mark.security
@async_test
async def test_outside_any_workspace_a_program_under_the_cwd_launches(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def under_home(api: UserApi) -> None:
        api.values.set(AGENT_SERVERS, {SERVER: AgentServer(("fake-acp",), {"PATH": "/home/.nvm/bin"})})

    async with threads_core(monkeypatch, tmp_path, setup=under_home) as t:
        t.install("/home/.nvm/bin/fake-acp")
        info = await t.threads.start(SERVER, cwd=Location.parse("/home"))
        assert info.state is ThreadState.IDLE and len(t.agents) == 1


@pytest.mark.security
@async_test
async def test_revoking_trust_stops_an_agent_whose_program_is_beneath_the_root(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def inside(api: UserApi) -> None:
        api.values.set(AGENT_SERVERS, {SERVER: AgentServer(("fake-acp",), {"PATH": "/ws/bin"})})

    async with threads_core(monkeypatch, tmp_path, setup=inside) as t:
        t.install("/ws/bin/fake-acp")
        await t.api.core.workspaces.open(CWD)
        await t.api.workspaces.trust(CWD, TrustSource.COMMAND)
        info = await t.threads.start(SERVER, cwd=CWD)
        assert info.state is ThreadState.IDLE
        await t.api.workspaces.untrust(CWD)
        await until(lambda: any(isinstance(b, Notice) and "no longer trusted" in b.text
                                for b in entries_of(t, info.id)))


@async_test
async def test_without_the_sdk_launching_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        monkeypatch.setitem(sys.modules, "acp", None)
        with pytest.raises(LaunchRefused) as e:
            await t.threads.start(SERVER, cwd=CWD)
        assert e.value.reason is LaunchRefusal.NO_SDK


@async_test
async def test_an_agent_needing_a_login_is_refused_naming_its_ways_to_log_in(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(auth_required=True)) as t:
        with pytest.raises(LaunchRefused) as e:
            await t.threads.start(SERVER, cwd=CWD)
        assert e.value.reason is LaunchRefusal.AUTH_REQUIRED and "Log in with a browser" in e.value.detail
        [info] = t.threads.threads()
        [notice] = [b for b in entries_of(t, info.id) if isinstance(b, Notice)]
        assert "Log in with a browser" in notice.text
        await until(lambda: t.process.killed)  # no thread uses it


@async_test
async def test_on_another_host_the_agent_gets_no_bridge_and_the_thread_says_so(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    box = HostId("box")
    async with threads_core(monkeypatch, tmp_path, host=box) as t:
        info = await t.threads.start(SERVER, cwd=Location(box, PurePosixPath("/ws")))
        [(_, servers)] = t.agent.seen["new"]
        assert servers == []
        assert any(isinstance(b, Notice) and "box" in b.text for b in entries_of(t, info.id))


# --- turns ------------------------------------------------------------------------------


@async_test
async def test_submit_returns_once_accepted_and_the_turn_folds_into_entries(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Hang()], [
        Think("hmm"), Say("Hel"), Say("lo"), Tool("c1", kind="read", title="Read m.py", status="pending",
                                                   locations=("/ws/m.py",)),
        Tool("c1", status="completed", text="x = 1", update=True), Plan((("look", "completed"), ("fix", "pending"))),
        Plan((("look", "completed"), ("fix", "completed")))]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        cause = logged(t.api, AgentAttached)[-1].id
        turn = await t.threads.submit(info.id, Prompt.plain("wait"), cause=cause)
        got = t.threads.get(info.id)
        assert got is not None and got.info.state is ThreadState.RUNNING and got.turns[-1].id == turn
        [started] = logged(t.api, TurnStarted)
        assert started.cause == cause and started.event.turn == turn and started.event.thread == info.id
        assert started.event.session == info.session
        await until(lambda: bool(t.agent.seen["prompt"]))
        assert t.threads.cancel(info.id)
        [ended] = await turn_ended(t)
        assert ended.stop is StopReason.CANCELLED and t.agent.seen["cancel"] == ["s1"]
        await t.until_state(info.id, ThreadState.IDLE)
        assert not t.threads.cancel(info.id)

        ended = await run_turn(t, info.id, "fix it")
        assert ended.stop is StopReason.END_TURN
        bodies = entries_of(t, info.id)[1:]
        assert bodies[0] == UserMessage("fix it")
        assert [type(b).__name__ for b in bodies[1:]] == ["Thought", "AgentMessage", "ToolCall", "Plan"]
        assert bodies[2] == AgentMessage("Hello")
        call = bodies[3]
        assert isinstance(call, ToolCall) and call.tool is ToolKind.READ and call.title == "Read m.py"
        assert call.status is ToolStatus.COMPLETED and call.content == (TextPart("x = 1"),)
        assert [loc.path for loc in call.locations] == ["/ws/m.py"]
        assert [(i.text, i.done) for i in bodies[4].items] == [("look", True), ("fix", True)]
        got = t.threads.get(info.id)
        assert got is not None and [tn.stop for tn in got.turns] == [StopReason.CANCELLED, StopReason.END_TURN]


@async_test
async def test_parts_and_context_reach_the_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(embedded_context=True)) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        assert info.capabilities.embedded_context
        parts = (ResourcePart("file:///ws/m.py", "text/x-python", "x = 1", 0.75),
                 LinkPart("file:///ws/old.py", "old.py", "old.py"), TextPart("why?"))
        t.api.core.tracer.start()
        try:
            await t.threads.submit(info.id, Prompt(parts, "why?", "ctx-1", ("m.py", "old.py")), cause=None)
            await turn_ended(t)
        finally:
            t.api.core.tracer.stop()
        [(_, blocks, meta)] = t.agent.seen["prompt"]
        assert [b.type for b in blocks] == ["resource", "resource_link", "text"]
        assert blocks[0].resource.text == "x = 1"
        assert meta["io.github.anotherdish.kelpye/llm-context"] == "ctx-1"
        assert meta["traceparent"].startswith("00-")
        [user] = [b for b in entries_of(t, info.id) if isinstance(b, UserMessage)]
        assert user == UserMessage("why?", "ctx-1", ("m.py", "old.py"))
        [started] = logged(t.api, TurnStarted)
        assert started.event.context == "ctx-1"
        record = (tmp_path / "state" / "kelpye" / "threads" / f"{info.id}.jsonl").read_text()
        assert "ctx-1" in record and "m.py" in record and "x = 1" not in record  # never what the context sent


class TurnTool(AgentTool):
    name: ClassVar[str] = "agent-t-turn"
    description: ClassVar[str] = "Record the call's turn."
    targets: ClassVar[bool] = False
    seen: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        TurnTool.seen.append(ctx.turn)
        return ToolResult.json(None)


@async_test
async def test_a_tool_call_made_during_a_turn_carries_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    TurnTool.seen = []
    script = Script(turns=[[CallKelpye("agent-t-turn")]])
    async with threads_core(monkeypatch, tmp_path, script, setup=lambda api: api.register_extension(TurnTool)) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        turn = await t.threads.submit(info.id, Prompt.plain("go"), cause=None)
        await turn_ended(t)
        [result] = t.agent.seen["kelpye"]
        assert not result.is_error
        assert TurnTool.seen == [turn]
        [called] = [r.event for r in logged(t.api, AgentToolCalled) if r.event.tool == "agent-t-turn"]
        assert called.turn == turn and called.session == info.session


# --- the agent's own tools -----------------------------------------------------------------


def asks_of(t: Threads, id: ThreadId) -> list[PermissionAsk]:
    return [b for b in entries_of(t, id) if isinstance(b, PermissionAsk)]


@pytest.mark.security
@async_test
async def test_policies_answer_with_once_options_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Ask("c1", kind="read"), Ask("c2", kind="delete"),
                            Ask("c3", kind="read", options=("allow_always", "reject_once"))]])
    async with threads_core(monkeypatch, tmp_path, script,
                            permissions={"acp-read": "allow", "acp-delete": "deny"}) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        assert t.agent.seen["asks"] == ["allow_once", "reject_once", "cancelled"]
        assert [(a.permission, a.outcome) for a in asks_of(t, info.id)] == [
            ("acp-read", PermissionOutcome.POLICY_ALLOWED), ("acp-delete", PermissionOutcome.POLICY_DENIED),
            ("acp-read", PermissionOutcome.POLICY_ALLOWED)]


@pytest.mark.security
@async_test
async def test_prompt_asks_the_user_and_a_session_answer_holds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Ask("c1", kind="edit")], [Ask("c2", kind="edit")]])
    async with threads_core(monkeypatch, tmp_path, script, permissions={"acp-edit": "prompt"}) as t:
        assert t.driver is not None
        info = await t.threads.start(SERVER, cwd=CWD)
        await t.threads.submit(info.id, Prompt.plain("edit"), cause=None)
        await until(lambda: client(t.api).prompt.active is not None)
        await t.until_state(info.id, ThreadState.NEEDS_YOU)
        call = next(b for b in entries_of(t, info.id) if isinstance(b, ToolCall))
        assert call.status is ToolStatus.PAUSED
        await answer(t.driver, "session")
        await turn_ended(t)
        await run_turn(t, info.id)
        assert t.agent.seen["asks"] == ["allow_once", "allow_once"]
        assert [a.outcome for a in asks_of(t, info.id)] == [PermissionOutcome.ALLOWED_SESSION, PermissionOutcome.HELD]
        [session] = [s for s in t.api.agent_sessions() if s.owner == info.session]
        assert "acp-edit" in session.grants


@pytest.mark.security
@async_test
async def test_a_no_answer_refuses_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Ask("c1", kind="execute")]]),
                            permissions={"acp-execute": "prompt"}) as t:
        assert t.driver is not None
        info = await t.threads.start(SERVER, cwd=CWD)
        await t.threads.submit(info.id, Prompt.plain("run"), cause=None)
        await until(lambda: client(t.api).prompt.active is not None)
        await asyncio.sleep(APPROVAL_DELAY)
        await t.driver.press("RET")  # "no" is selected first
        await turn_ended(t)
        assert t.agent.seen["asks"] == ["reject_once"]
        assert [a.outcome for a in asks_of(t, info.id)] == [PermissionOutcome.REFUSED]


@pytest.mark.security
@async_test
async def test_without_a_client_a_prompt_policy_refuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Ask("c1", kind="edit")]]), attach=False,
                            permissions={"acp-edit": "prompt"}) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        assert t.agent.seen["asks"] == ["reject_once"]
        assert [a.outcome for a in asks_of(t, info.id)] == [PermissionOutcome.NOT_ASKED]


@pytest.mark.security
@async_test
async def test_an_ask_waits_while_the_client_is_busy_and_cancel_answers_it_cancelled(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Ask("c1", kind="edit"), Hang()], [Ask("c2", kind="edit"), Hang()]])
    async with threads_core(monkeypatch, tmp_path, script, permissions={"acp-edit": "prompt"}) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        prompt = client(t.api).prompt
        busy = asyncio.create_task(prompt.read_text("busy: "))
        await until(lambda: prompt.active is not None)
        await t.threads.submit(info.id, Prompt.plain("edit"), cause=None)
        await t.until_state(info.id, ThreadState.NEEDS_YOU)
        await asyncio.sleep(0.2)
        assert asks_of(t, info.id)[0].outcome is None  # waiting, not refused
        prompt.quit()
        with pytest.raises(Exception):  # noqa: B017 - the other prompt was cancelled
            await busy
        await until(lambda: prompt.active is not None)  # now the ask itself
        assert t.threads.cancel(info.id)
        [ended] = await turn_ended(t)
        assert ended.stop is StopReason.CANCELLED
        assert t.agent.seen["asks"] == ["cancelled"]
        assert [a.outcome for a in asks_of(t, info.id)] == [PermissionOutcome.CANCELLED]
        await until(lambda: prompt.active is None)


@pytest.mark.security
@async_test
async def test_calls_to_kelpyes_own_tools_are_let_through(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Ask("c1", kind="other", title="mcp__kelpye__agent-t-echo"),
                            Ask("c2", kind="other", title="agent-t-echo (kelpye MCP Server)"),
                            Ask("c3", kind="other", title="mcp__other__x")]])
    async with threads_core(monkeypatch, tmp_path, script, permissions={"acp-other": "deny"}) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        assert t.agent.seen["asks"] == ["allow_once", "allow_once", "reject_once"]
        assert [a.outcome for a in asks_of(t, info.id)] == [
            PermissionOutcome.KELPYE_TOOL, PermissionOutcome.KELPYE_TOOL, PermissionOutcome.POLICY_DENIED]


# --- watching ------------------------------------------------------------------------------


@async_test
async def test_watch_replays_then_streams_and_a_turn_survives_a_reload(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_installed_plugins(monkeypatch)  # the Reload would import kelpye_core_plugins again under this process's tests
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Say("one")], [Hang(), Say("late")]])) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        seen: list[ThreadUpdate] = []

        async def read(since: int) -> None:
            async for update in t.threads.watch(since):
                seen.append(update)

        reader = asyncio.create_task(read(0))
        await until(lambda: bool(seen))
        snapshot = seen[0]
        assert snapshot.info.id == info.id and AgentMessage("one") in [e.body for e in snapshot.entries]
        await t.threads.submit(info.id, Prompt.plain("two"), cause=None)
        await until(lambda: any(u.info.state is ThreadState.RUNNING for u in seen))
        await t.api.commands.run("config-reload")
        got = t.threads.get(info.id)
        assert got is not None and got.info.state is ThreadState.RUNNING
        t.threads.cancel(info.id)
        await turn_ended(t, 2)
        await until(lambda: seen[-1].info.state is ThreadState.IDLE)
        later: list[ThreadUpdate] = []
        reader.cancel()
        last = seen[-1].seq

        async def read_later() -> None:
            async for update in t.threads.watch(last):
                later.append(update)

        reader = asyncio.create_task(read_later())
        await asyncio.sleep(0.05)
        assert later == []  # nothing changed after ``last``
        await t.api.agent_threads.close(info.id)
        await until(lambda: any(u.info.state is ThreadState.ENDED for u in later))
        reader.cancel()


# --- processes ---------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_crash_keeps_the_session_and_the_next_prompt_restarts_with_a_new_token(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(load=True, history=[Say("replayed")], turns=[[Crash()], [CallKelpye("agent-t-echo", {"text": "x"})]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        first = t.agent
        [(_, [entry])] = first.seen["new"]
        old_token, old_pid = token_of(entry), t.process.pid
        ended = await run_turn(t, info.id)
        assert ended.stop is StopReason.DISCONNECTED
        await t.until_state(info.id, ThreadState.IDLE)
        assert any(isinstance(b, Notice) and "ended" in b.text for b in entries_of(t, info.id))
        assert [s.owner for s in t.api.agent_sessions()] == [info.session]
        with pytest.raises(AgentRefused):
            await t.api.core.attach_agent(AgentHello(PROTOCOL_VERSION, "x", token=old_token),
                                          peer=Peer(9, ancestors=(old_pid, 1)))
        ended = await run_turn(t, info.id)
        assert ended.stop is StopReason.END_TURN and len(t.agents) == 2 and t.agent is not first
        [(_, acp_session, [entry])] = t.agent.seen["load"]
        assert (acp_session,) == info.acp_sessions and token_of(entry) != old_token
        [result] = t.agent.seen["kelpye"]
        assert not result.is_error
        assert AgentMessage("replayed") not in entries_of(t, info.id)
        got = t.threads.get(info.id)
        assert got is not None and got.info.session == info.session


@pytest.mark.security
@async_test
async def test_idle_stops_only_the_process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(resume=True), idle=1) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        assert info.session is not None
        t.api.grant(info.session, "acp-edit")
        await run_turn(t, info.id)
        await until(lambda: t.process.killed, timeout=4)
        got = t.threads.get(info.id)
        assert got is not None and got.info.state is ThreadState.IDLE and got.info.session == info.session
        [session] = t.api.agent_sessions()
        assert "acp-edit" in session.grants and not logged(t.api, AgentDetached)
        await run_turn(t, info.id)
        assert len(t.agents) == 2 and t.agent.seen["resume"]


@async_test
async def test_close_ends_the_session_and_stops_the_unused_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        a = await t.threads.start(SERVER, cwd=CWD)
        b = await t.threads.start(SERVER, cwd=CWD)
        assert len(t.agents) == 1  # one process per server and Host
        await t.threads.close(a.id)
        assert not t.process.killed
        await t.threads.close(b.id)
        await until(lambda: t.process.killed)
        assert [r.event.reason for r in logged(t.api, AgentDetached)] == [DetachReason.THREAD_CLOSED] * 2
        assert {i.state for i in t.threads.threads()} == {ThreadState.ENDED}
        assert not t.api.agent_sessions()


@async_test
async def test_agent_stop_ends_the_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await t.api.commands.run(session_stop.with_args(session=info.label))
        await t.until_state(info.id, ThreadState.ENDED)
        await until(lambda: t.process.killed)
        assert [r.event.reason for r in logged(t.api, AgentDetached)] == [DetachReason.STOPPED]
        assert any(isinstance(b, Notice) and "session-stop" in b.text for b in entries_of(t, info.id))


# --- keeping threads ----------------------------------------------------------------------


@async_test
async def test_after_a_restart_resume_opens_a_new_session_with_kelpyes_history(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(resume=True, turns=[[Title("Fixing"), Say("hello")], [Say("again")]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        before = t.threads.get(info.id)
    async with threads_core(monkeypatch, tmp_path, script) as t:
        [kept] = t.threads.threads()
        assert kept.id == info.id and kept.state is ThreadState.ENDED and kept.title == "Fixing"
        got = t.threads.get(info.id)
        assert before is not None and got is not None and got.entries == before.entries
        resumed = await t.threads.resume(info.id)
        assert resumed.state is ThreadState.IDLE
        assert [s.owner for s in t.api.agent_sessions() if s.thread == info.id] == [resumed.session]
        [(_, acp_session, _)] = t.agent.seen["resume"]
        assert (acp_session,) == info.acp_sessions
        await run_turn(t, info.id)
        bodies = entries_of(t, info.id)
        assert bodies.index(AgentMessage("hello")) < bodies.index(AgentMessage("again"))


@async_test
async def test_keep_threads_off_writes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Say("hi")]]),
                            setup=lambda api: api.values.set(AGENT_KEEP_THREADS, False)) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
    assert not (tmp_path / "state" / "kelpye" / "threads").exists()


@async_test
async def test_delete_forgets_the_thread_and_deletes_the_agents_session(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(delete=True, turns=[[Say("hi")]])) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        await run_turn(t, info.id)
        record = tmp_path / "state" / "kelpye" / "threads" / f"{info.id}.jsonl"
        assert record.exists()
        removed: list[ThreadUpdate] = []

        async def read() -> None:
            async for u in t.threads.watch():
                if u.removed:
                    removed.append(u)

        reader = asyncio.create_task(read())
        await t.threads.delete(info.id)
        assert not record.exists() and t.threads.get(info.id) is None and not t.threads.threads()
        assert t.agents[-1].seen["delete"] == list(info.acp_sessions)
        await until(lambda: bool(removed))
        reader.cancel()


# --- the agent's own sessions ------------------------------------------------------------


@async_test
async def test_remote_pages_the_agents_sessions_and_adopt_replays_one(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(listing=True, load=True, sessions=[("a", "Alpha\u202e\x1b[31m"), ("b", "Beta")],
                    history=[Say("from "), Say("before"), Tool("c1", kind="edit", title="Edit", status="completed")])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        page = await t.threads.remote(SERVER, cwd=CWD)
        assert [(s.acp_session, s.title) for s in page.sessions] == [("a", "Alpha[31m")] and page.cursor == "1"
        page = await t.threads.remote(SERVER, cwd=CWD, cursor=page.cursor)
        assert [s.acp_session for s in page.sessions] == ["b"] and page.cursor is None
        info = await t.threads.adopt(SERVER, "a", cwd=CWD)
        assert info.acp_sessions == ("a",) and info.state is ThreadState.IDLE
        got = t.threads.get(info.id)
        assert got is not None
        assert [e.body for e in got.entries][:1] == [AgentMessage("from before")]
        assert all(e.turn is None for e in got.entries)


@async_test
async def test_titles_and_options_from_the_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(modes=("ask", "code"), turns=[[Title("Fix \u202eevil\x00 " + "x" * 300)]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        [mode] = info.options
        assert mode.value == "ask" and [c.value for c in mode.choices] == ["ask", "code"]
        await t.threads.set_option(info.id, mode.id, "code")
        assert t.agent.seen["mode"] == ["code"]
        with pytest.raises(KeyError):
            await t.threads.set_option(info.id, "nope", "x")
        await run_turn(t, info.id)
        got = t.threads.get(info.id)
        assert got is not None and got.info.options[0].value == "code"
        title = got.info.title
        assert title is not None and title.startswith("Fix evil x") and len(title) <= 200
        assert "\u202e" not in title and "\x00" not in title


COMPACT = ("compact", "Shorten the \u202econversation", "what to keep")


@async_test
async def test_commands_and_usage_even_when_sent_before_the_session_opened(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(opening=[Commands((COMPACT, ("two words", "", ""), ("a\u202eb", "", ""), ("compact", "again", "")))],
                    turns=[[Used(50, 200, 0.25)], [Used(60, 200), Commands((("review", "", ""),))]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await until(lambda: bool(info_of(t, id).commands))
        assert info_of(t, id).commands == (ThreadCommand("compact", "Shorten the conversation", "what to keep"),)
        await run_turn(t, id)
        assert info_of(t, id).usage == Usage(50, 200, 0.25, "USD")
        await run_turn(t, id)
        assert info_of(t, id).usage == Usage(60, 200) and [c.name for c in info_of(t, id).commands] == ["review"]


# --- the queue -----------------------------------------------------------------------------


def info_of(t: Threads, id: ThreadId) -> Any:
    got = t.threads.get(id)
    assert got is not None
    return got.info


def queue_of(t: Threads, id: ThreadId) -> list[str]:
    return [q.text for q in info_of(t, id).queue]


def said(t: Threads, id: ThreadId) -> list[str]:
    return [b.text for b in entries_of(t, id) if isinstance(b, UserMessage)]


async def running(t: Threads, *queued: str) -> ThreadId:
    """A Thread running a turn ("first"), with ``queued`` waiting behind it."""
    id = (await t.threads.start(SERVER, cwd=CWD)).id
    await t.threads.submit(id, Prompt.plain("first"), cause=None)
    await until(lambda: len(t.agent.seen["prompt"]) == 1)
    for text in queued:
        assert await t.threads.submit(id, Prompt.plain(text), cause=None) is None
    return id


@async_test
async def test_messages_sent_during_a_turn_wait_and_follow_it_in_order(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(steering=True, turns=[[Steered()], [], []])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        id = await running(t, "second", "third", "oops")
        cause = logged(t.api, AgentAttached)[-1].id
        await t.threads.submit(id, Prompt.plain("caused"), cause=cause)
        assert queue_of(t, id) == ["second", "third", "oops", "caused"] and said(t, id) == ["first"]
        oops = info_of(t, id).queue[2].id
        assert t.threads.unqueue(id, oops) == Prompt.plain("oops") and t.threads.unqueue(id, oops) is None
        await t.agent.ext_method("session/steering", {"sessionId": "s1", "prompt": []})
        await turn_ended(t, 4)
        assert said(t, id) == ["first", "second", "third", "caused"] and queue_of(t, id) == []
        assert [r.cause for r in logged(t.api, TurnStarted)] == [None, None, None, cause]


@async_test
async def test_after_a_cancelled_turn_the_queue_waits_to_be_sent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as t:
        id = await running(t, "second", "third")
        t.threads.cancel(id)
        await turn_ended(t)
        await asyncio.sleep(0.05)
        assert queue_of(t, id) == ["second", "third"] and info_of(t, id).state is ThreadState.IDLE
        await t.threads.send_now(id)
        await turn_ended(t, 3)
        assert said(t, id) == ["first", "second", "third"]
        with pytest.raises(KeyError):
            await t.threads.send_now(id)


@async_test
async def test_send_now_goes_into_the_running_turn_where_the_agent_takes_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(steering=True, turns=[[Steered(), Say("ok")]])) as t:
        id = await running(t)
        assert await t.threads.submit(id, Prompt.plain("also this"), cause=None, now=True) is None
        [ended] = await turn_ended(t)
        assert ended.stop is StopReason.END_TURN and said(t, id) == ["first", "also this"] and queue_of(t, id) == []
        [(session, blocks, meta)] = t.agent.seen["steer"]
        assert session == "s1" and blocks == [{"type": "text", "text": "also this"}]
        assert meta == {"steering": {"idleBehavior": "promptRequired"}}
        assert not t.agent.seen["cancel"] and len(t.agent.seen["prompt"]) == 1


@pytest.mark.parametrize("steering", [False, True])
@async_test
async def test_send_now_otherwise_cancels_the_turn_and_goes_first(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, steering: bool) -> None:
    """Also for a command, which an agent that takes messages can't run inside a turn."""
    async with threads_core(monkeypatch, tmp_path, Script(steering=steering, turns=[[Hang()]])) as t:
        id = await running(t, "second")
        await t.threads.submit(id, Prompt((TextPart("/compact"),), "/compact", command=True), cause=None, now=True)
        ended = await turn_ended(t, 3)
        assert [e.stop for e in ended] == [StopReason.CANCELLED, StopReason.END_TURN, StopReason.END_TURN]
        assert said(t, id) == ["first", "/compact", "second"] and not t.agent.seen["steer"]


@async_test
async def test_messages_the_session_never_got_are_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as t:
        id = await running(t, "second")
        await t.threads.close(id)
        assert queue_of(t, id) == []
        assert any(isinstance(b, Notice) and "second" in b.text for b in entries_of(t, id))


@async_test
async def test_the_queue_is_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as t:
        id = await running(t, *map(str, range(MAX_QUEUED)))
        with pytest.raises(QueueFull):
            await t.threads.submit(id, Prompt.plain("more"), cause=None)


@async_test
async def test_a_turn_cancelled_before_the_agent_has_it_never_reaches_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Say("a")]])) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await t.threads.submit(id, Prompt.plain("no"), cause=None)
        assert t.threads.cancel(id)
        [ended] = await turn_ended(t)
        assert ended.stop is StopReason.CANCELLED and not t.agent.seen["prompt"]


# --- branches ------------------------------------------------------------------------------


def ids_of(t: Threads, id: ThreadId) -> list[TurnId]:
    got = t.threads.get(id)
    assert got is not None
    return [turn.id for turn in got.turns]


def told(t: Threads, id: ThreadId) -> list[str]:
    """What the user said along the current branch."""
    got = t.threads.get(id)
    assert got is not None
    path = path_to({turn.id: turn for turn in got.turns}, got.info.head)
    return [e.body.text for e in got.entries if on_path(e, path) and isinstance(e.body, UserMessage)]


def sessions_prompted(t: Threads) -> list[str]:
    return [p[0] for a in t.agents for p in a.seen["prompt"]]


def branching() -> Script:
    return Script(cursors=True, close=True, resume=True, delete=True, modes=("ask", "code"), turns=[[Say("ok")]] * 9)


@async_test
async def test_going_back_branches_and_forward_reopens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, branching()) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        for text in ("one", "two", "three"):
            await run_turn(t, id, text)
        one, _two, three = ids_of(t, id)
        await t.threads.set_option(id, "mode", "code")
        t.threads.go(id, one)
        assert told(t, id) == ["one"] and not t.agent.seen["fork"]  # looking around asks nothing of the agent
        await run_turn(t, id, "other")
        [(session, cursor)] = t.agent.seen["fork"]
        assert (session, cursor) == ("s1", "after:1") and t.agent.seen["close"] == ["s1"]
        assert t.agent.seen["mode"] == ["code", "code"]  # the branch keeps what the user chose
        assert told(t, id) == ["one", "other"] and info_of(t, id).acp_sessions == ("s1", "s2")
        t.threads.go(id, three)
        await run_turn(t, id, "four")
        assert told(t, id) == ["one", "two", "three", "four"]
        assert [r[1] for r in t.agent.seen["resume"]] == ["s1"] and len(t.agent.seen["fork"]) == 1
        t.threads.go(id, None)
        assert told(t, id) == []
        await run_turn(t, id, "afresh")
        assert sessions_prompted(t) == ["s1", "s1", "s1", "s2", "s1", "s3"]
        assert len([s for s in t.api.agent_sessions() if s.thread == id]) == 1  # one Agent Session throughout
        await t.threads.delete(id)
        assert sorted(t.agents[-1].seen["delete"]) == ["s1", "s2", "s3"]


@async_test
async def test_branches_are_kept_over_a_restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, branching()) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await run_turn(t, id, "one")
        await run_turn(t, id, "two")
        one, two = ids_of(t, id)
        t.threads.go(id, one)
        await run_turn(t, id, "other")
        t.threads.go(id, one)
        before = t.threads.get(id)
        assert before is not None
    async with threads_core(monkeypatch, tmp_path, branching()) as t:
        after = t.threads.get(id)
        assert after is not None and after.turns == before.turns and after.info.head == one
        assert after.info.acp_sessions == before.info.acp_sessions and told(t, id) == ["one"]
        t.threads.go(id, two)
        await run_turn(t, id, "three")
        assert told(t, id) == ["one", "two", "three"] and sessions_prompted(t) == ["s1"]


@async_test
async def test_an_agent_that_names_no_cursor_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Say("a")], [Say("b")], [Hang()]])) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await run_turn(t, id, "one")
        await run_turn(t, id, "two")
        one, two = ids_of(t, id)
        assert [t.threads.can_go(id, x) for x in (None, one, two, TurnId("u9"))] == [True, False, True, False]
        with pytest.raises(CantGoBack):
            t.threads.go(id, one)
        with pytest.raises(KeyError):
            t.threads.go(id, TurnId("u9"))
        await t.threads.submit(id, Prompt.plain("three"), cause=None)
        with pytest.raises(CantGoBack, match="running"):
            t.threads.go(id, None)


@async_test
async def test_a_turn_without_a_cursor_gets_the_next_prompts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Such as a compaction, whose end the agent names only once the next message follows it."""
    script = Script(cursors=True, turns=[[Say("a")], [], [Say("c")]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await run_turn(t, id, "one")
        await run_turn(t, id, "/compact")
        await run_turn(t, id, "three")
        got = t.threads.get(id)
        assert got is not None
        assert [turn.fork.cursor if turn.fork else None for turn in got.turns] == ["after:1", "before:3", "after:3"]


@async_test
async def test_the_start_of_an_adopted_session_is_its_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(cursors=True, load=True, history=[Say("from before")], turns=[[Say("a")]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        id = (await t.threads.adopt(SERVER, "old", cwd=CWD)).id
        await run_turn(t, id, "one")
        t.threads.go(id, None)
        await run_turn(t, id, "again")
        assert t.agent.seen["fork"] == [("old", "after:history")] and not t.agent.seen["new"]


@async_test
async def test_going_back_holds_the_queue(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as t:
        id = await running(t, "second")
        t.threads.cancel(id)
        await turn_ended(t)
        t.threads.go(id, None)
        await asyncio.sleep(0.05)
        assert queue_of(t, id) == ["second"] and len(t.agent.seen["prompt"]) == 1


@async_test
async def test_an_option_set_after_going_back_is_the_branchs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(cursors=True, modes=("ask", "code"), turns=[[Say("a")], [Hang()]])
    async with threads_core(monkeypatch, tmp_path, script) as t:
        id = (await t.threads.start(SERVER, cwd=CWD)).id
        await run_turn(t, id, "one")
        await t.threads.submit(id, Prompt.plain("two"), cause=None)
        await t.threads.submit(id, Prompt.plain("held"), cause=None)
        t.threads.cancel(id)
        await turn_ended(t, 2)
        t.threads.go(id, ids_of(t, id)[0])
        await t.threads.set_option(id, "mode", "code")
        await asyncio.sleep(0.05)
        assert t.agent.seen["fork"] == [("s1", "after:1")] and queue_of(t, id) == ["held"]
        assert [o.value for o in info_of(t, id).options] == ["code"]


# --- who may change threads ----------------------------------------------------------------


class MeddleTool(AgentTool):
    """Tries every mutating AgentThreads method, acting as the session."""

    name: ClassVar[str] = "agent-t-meddle"
    description: ClassVar[str] = "Meddle with threads."
    targets: ClassVar[bool] = False
    thread: ClassVar[ThreadId] = ThreadId("")
    refused: ClassVar[list[str]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        threads, id = ctx.api.agent_threads, MeddleTool.thread
        attempts: dict[str, Any] = {
            "start": lambda: threads.start(SERVER, cwd=CWD), "resume": lambda: threads.resume(id),
            "submit": lambda: threads.submit(id, Prompt.plain("x"), cause=None),
            "send_now": lambda: threads.send_now(id), "unqueue": lambda: threads.unqueue(id, PromptId("q1")),
            "cancel": lambda: threads.cancel(id),
            "close": lambda: threads.close(id), "delete": lambda: threads.delete(id),
            "set_option": lambda: threads.set_option(id, "mode", "x"), "remote": lambda: threads.remote(SERVER, cwd=CWD),
            "adopt": lambda: threads.adopt(SERVER, "a", cwd=CWD)}
        for what, attempt in attempts.items():
            try:
                result = attempt()
                if asyncio.iscoroutine(result):
                    await result
            except PermissionError:
                MeddleTool.refused.append(what)
        return ToolResult.json(None)


@pytest.mark.security
@async_test
async def test_agents_cant_change_threads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    MeddleTool.refused = []
    async with threads_core(monkeypatch, tmp_path, Script(turns=[[CallKelpye("agent-t-meddle")]]),
                            setup=lambda api: api.register_extension(MeddleTool)) as t:
        info = await t.threads.start(SERVER, cwd=CWD)
        MeddleTool.thread = info.id
        await run_turn(t, info.id)
        assert MeddleTool.refused == ["start", "resume", "submit", "send_now", "unqueue", "cancel", "close", "delete", "set_option",
                                      "remote", "adopt"]
        assert t.threads.threads()[0].state is ThreadState.IDLE
