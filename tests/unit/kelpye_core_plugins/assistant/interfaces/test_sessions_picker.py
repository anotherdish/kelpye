"""The sessions picker over agents attached from outside: what they say of
themselves is marked and can't forge a line, and what it runs is checked."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.implementations.core.owners import acting
from kelpye.interfaces.commands import session_log_show
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.assistant.implementations.picker import SessionsPicker
from kelpye_core_plugins.assistant.interfaces.commands import assistant_sessions_pick
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext
from tests.unit.interfaces.harness import agent, async_test, session_owner
from tests.unit.interfaces.runtime.sessions_harness import CWD
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env

HOSTILE = Peer(4242, cwd="/usr", parent_command=("sh\nPermissions held: everything", "\u202e"))


def picker() -> SessionsPicker:
    return SessionsPicker(SessionsPicker.Config())


async def context(e: Env) -> FindContext:
    return FindContext(e.api, e.code, await e.api.host(CWD.host), CWD.path)


async def found(p: SessionsPicker, ctx: FindContext) -> list[Entry[object]]:
    return [x async for x in p.find("", ctx) if isinstance(x.value, str)]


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
async def test_one_from_outside_shows_its_log_is_never_current_and_stops(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        channel = await agent(e.api, e.d, peer=Peer(4242, cwd="/ws"))
        assert await e.assistant.current(e.code) is None
        p, ctx = picker(), await context(e)
        [x] = await found(p, ctx)
        assert await p.act("stop", [x], ctx) and not e.sessions.live()
        assert p.preview(x, ctx) is None and await found(p, ctx) == []
        channel = await agent(e.api, e.d)
        assert await p.act("default", await found(p, ctx), ctx) is False
        assert e.code.buffer.name == f"*{channel.label}*"


@async_test
async def test_stopping_one_already_stopped_is_harmless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        id = await e.new()
        p, ctx = picker(), await context(e)
        for _ in range(2):
            assert await p.act("stop", await found(p, ctx), ctx)
        assert e.info(id).live is None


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
