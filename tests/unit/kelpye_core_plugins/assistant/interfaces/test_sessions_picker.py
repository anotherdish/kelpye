"""The sessions picker: what agents attached from outside say of themselves is
marked and can't forge a line, and what it runs is checked."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.implementations.core.owners import acting
from kelpye.interfaces.commands import session_log_show
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import LOCAL
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.assistant.implementations.picker import Resume, SessionsPicker, Value
from kelpye_core_plugins.assistant.interfaces.commands import assistant_sessions_pick
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext
from tests.unit.interfaces.harness import agent, async_test, session_owner
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env

HOSTILE = Peer(4242, cwd="/usr", parent_command=("sh\nPermissions held: everything", "\u202e"))


def picker() -> SessionsPicker:
    return SessionsPicker(SessionsPicker.Config())


async def context(e: Env) -> FindContext:
    return FindContext(e.api, e.code, await e.api.host(LOCAL), e.root)


async def found(p: SessionsPicker, ctx: FindContext) -> list[Entry[Value]]:
    return [x async for x in p.find("", ctx) if not isinstance(x.value, Resume)]


@pytest.mark.security
@async_test
async def test_reported_facts_are_marked_and_cant_forge_a_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        channel = await agent(e.api, e.d, peer=HOSTILE)
        e.api.grant(await session_owner(e.api, channel), "agent-repl-eval")
        p, ctx = picker(), await context(e)
        [x] = await found(p, ctx)
        assert x.label == channel.label and "attached from outside" in x.detail
        shown = p.preview(x, ctx)
        assert shown is not None and shown.text is not None and "\u202e" not in shown.text
        lines = shown.text.splitlines()
        assert [n for n in lines if n.startswith("Permissions held")] == ["Permissions held: agent-repl-eval"]
        assert all(n.endswith("(self-reported)") for n in lines if n.startswith(("Name:", "Version:")))
        assert all(n.endswith("(reported)") for n in lines if n.startswith(("Pid:", "Parent")))


@async_test
async def test_one_from_outside_shows_its_log_and_one_of_ours_its_terminal(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        channel = await agent(e.api, e.d)
        p, ctx = picker(), await context(e)
        assert await p.act("default", await found(p, ctx), ctx) is False
        assert client(e.api).layout.active.buffer.name == f"*{channel.label}*"
        info, terminal = await e.new()
        client(e.api).layout.focus(e.code)
        ctx = await context(e)
        ours = [x for x in await found(p, ctx) if x.value == info.id]
        await p.act("default", ours, ctx)
        assert client(e.api).layout.active.buffer is terminal.buffer
        for _ in range(2):  # stopping one already stopped is harmless
            assert await p.act("stop", ours, ctx)
        assert info.id not in {s.id for s in e.api.agent_sessions.live()}


@async_test
async def test_resuming_opens_the_harnesss_own_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        p, ctx = picker(), await context(e)
        [x] = [x async for x in p.find("", ctx)]
        await p.act("default", [x], ctx)
        await until(lambda: len(e.starts()) == 1)
        assert e.starts()[0]["argv"][-1] == "--resume"


@pytest.mark.security
@async_test
async def test_an_agent_picking_one_needs_the_logs_permission(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path,
                   then=lambda api: api.values.update(AGENT_PERMISSIONS, {session_log_show: "deny"})) as e:
        await agent(e.api, e.d)
        p, ctx, before = picker(), await context(e), e.code.buffer
        entries = await found(p, ctx)
        with acting(e.api.core.agents.sessions[0].owner), pytest.raises(PermissionDenied):
            await p.act("default", entries, ctx)
        assert e.code.buffer is before


@pytest.mark.security
@async_test
async def test_an_agent_cant_answer_it_for_the_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, permissions={"agent-keys-send": "allow"},
                   then=lambda api: api.keymap.bind(KeyBind("<f9>", assistant_sessions_pick))) as e:
        channel = await agent(e.api, e.d)
        c = client(e.api)
        await e.d.press("<f9>")
        await until(lambda: c.prompt.active is not None and bool(c.prompt.active.candidates))
        await channel.call("agent-keys-send", {"keys": "RET"})
        await asyncio.sleep(0.05)
        assert c.prompt.active is not None
        await e.d.press("C-g")
