"""The ``agent-annotations-*`` Agent Tools, through a real Agent Session:
results, errors, caps, reaching only the session's own annotations, the
Walkthrough handoff, and the session going away."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.ui.agent import AgentChannel, TextContent, ToolResult
from kelpye_core_plugins.agent.interfaces import RUN_COMMAND
from kelpye_core_plugins.annotations.implementations import store as store_module
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD, AGENT_CLEAR, AGENT_LIST, AGENT_WALKTHROUGH
from kelpye_core_plugins.annotations.interfaces.commands import (
    annotations_clear,
    annotations_toggle,
    annotations_walkthrough_save,
    annotations_walkthrough_stop,
)
from kelpye_core_plugins.annotations.interfaces.models import MAX_PER_CALL
from tests.unit.interfaces.harness import agent, async_test, session_owner
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.helpers import OTHER_ORIGIN, Env, env

QUOTE = {"kind": "quote", "exact": "return x", "path": "m.py"}


def ok(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def error(result: ToolResult) -> str:
    assert result.is_error, result
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent))


async def attach(e: Env) -> tuple[AgentChannel, str]:
    channel = await agent(e.api, e.d)
    return channel, await session_owner(e.api, channel)


def item(selector: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    return {"selector": selector or QUOTE, "body": "why", **kw}


@async_test
async def test_add_list_and_clear(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel, owner = await attach(e)
        got = ok(await channel.call(AGENT_ADD, {"annotations": [item(label="ret")]}))
        [row] = got["annotations"]
        assert row == {"id": row["id"], "kind": "quote", "path": "m.py", "start": [2, 5], "end": [2, 13],
                       "label": "ret"}
        [placed] = e.annotations.placed()
        assert placed.origin.owner == owner and placed.origin.label == channel.label
        listed = ok(await channel.call(AGENT_LIST, {}))
        assert [r["id"] for r in listed["annotations"]] == [row["id"]] and listed["walkthrough"] is None
        cleared = ok(await channel.call(AGENT_CLEAR, {"ids": [row["id"], "a999"]}))
        assert cleared["removed"] == [row["id"]] and cleared["unknown"] == ["a999"]
        assert e.annotations.placed() == []


@async_test
async def test_errors_name_every_failing_item_and_place_nothing(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel, _ = await attach(e)
        text = error(await channel.call(AGENT_ADD, {"annotations": [
            item(), item({"kind": "quote", "exact": "nope", "path": "m.py"}),
            item({"kind": "file", "path": "../../etc/passwd"})]}))
        assert "[1] not-found" in text and "[2] refused" in text
        assert not e.annotations.placed()
        bad = error(await channel.call(AGENT_ADD, {"annotations": [item({"kind": "quote", "exact": "x"})]}))
        assert "exactly one of path and buffer" in bad
        many = error(await channel.call(AGENT_ADD, {"annotations": [item()] * (MAX_PER_CALL + 1)}))
        assert "annotations" in many and "maxItems" in many


@async_test
async def test_the_per_session_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "MAX_PER_SESSION", 2)
    async with env(tmp_path) as e:
        channel, _ = await attach(e)
        ok(await channel.call(AGENT_ADD, {"annotations": [item(), item()]}))
        assert "at most 2" in error(await channel.call(AGENT_ADD, {"annotations": [item()]}))


@async_test
async def test_a_session_reaches_only_its_own(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [theirs] = await e.add(origin=OTHER_ORIGIN)
        channel, _ = await attach(e)
        ok(await channel.call(AGENT_ADD, {"annotations": [item()]}))
        cleared = ok(await channel.call(AGENT_CLEAR, {"ids": [theirs.id]}))
        assert cleared["removed"] == [] and cleared["unknown"] == [theirs.id]
        ok(await channel.call(AGENT_CLEAR, {}))
        assert [p.id for p in e.annotations.placed()] == [theirs.id]
        assert len(ok(await channel.call(AGENT_LIST, {}))["annotations"]) == 0
        # the Commands, run by the agent, can't reach the other Origin either
        for name in (annotations_clear.name, annotations_toggle.name):
            ran = ok(await channel.call("agent-command-run", {"command": name, "args": {"origin": OTHER_ORIGIN.owner}}))
            assert ran["outcome"] == "failed" and "of yours" in ran["error"]
        assert e.annotations.origins()[-1].visible
        assert [p.id for p in e.annotations.placed()] == [theirs.id]


@async_test
async def test_a_walkthrough_from_an_agent(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel, owner = await attach(e)
        got = ok(await channel.call(AGENT_WALKTHROUGH, {"title": "Tour", "steps": [
            item({"kind": "quote", "exact": "def f", "path": "m.py"}, label="f"),
            item({"kind": "quote", "exact": "class A", "path": "m.py"})]}))
        assert got["walkthrough"].startswith("walkthrough#") and got["current"] == 1
        assert got["outline"] == ["1. f", "2. why"]
        listed = ok(await channel.call(AGENT_LIST, {}))
        assert listed["annotations"] == [] and listed["walkthrough"]["yours"] is True
        assert [r["step"] for r in listed["walkthrough"]["step_rows"]] == [1, 2]
        ok(await channel.call(AGENT_CLEAR, {"walkthrough": True}))
        await asyncio.sleep(0.05)
        assert ok(await channel.call(AGENT_LIST, {}))["walkthrough"] is None


@async_test
async def test_another_sessions_walkthrough_waits_for_the_user(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        from tests.unit.kelpye_core_plugins.annotations.helpers import draft

        await e.walkthroughs.start(OTHER_ORIGIN, draft(), client=client(e.api), view=e.view)
        channel, _ = await attach(e)
        call = asyncio.create_task(channel.call(AGENT_WALKTHROUGH, {"title": "Mine", "steps": [item()]}))
        while client(e.api).prompt.active is None:
            await asyncio.sleep(0.01)
        assert "Replace" in client(e.api).prompt.active.label  # type: ignore[union-attr]
        await e.d.press("RET")  # yes is first
        got = ok(await call)
        assert got["current"] == 1


@pytest.mark.security
@async_test
async def test_only_its_own_session_may_stop_a_walkthrough(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        mine, theirs = [(await attach(e))[0] for _ in range(2)]
        ok(await mine.call(AGENT_WALKTHROUGH, {"title": "T", "steps": [item()]}))
        stop = {"command": annotations_walkthrough_stop.name}
        assert "only the user" in ok(await theirs.call(RUN_COMMAND, stop))["error"]
        assert len(e.annotations.placed()) == 1
        ok(await mine.call(RUN_COMMAND, stop))
        assert e.annotations.placed() == []


@async_test
async def test_a_sessions_annotations_stay_once_it_ends(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel, owner = await attach(e)
        ok(await channel.call(AGENT_ADD, {"annotations": [item()]}))
        await channel.close()
        await until(lambda: e.annotations.origins()[0].ended)
        [state] = e.annotations.origins()
        assert state.origin.owner == owner and state.origin.label == channel.label
        assert state.visible and len(e.annotations.placed()) == 1
        other, _ = await attach(e)
        assert ok(await other.call(AGENT_LIST, {}))["annotations"] == []  # nor may a later one clear them
        assert ok(await other.call(AGENT_CLEAR, {}))["removed"] == [] and len(e.annotations.placed()) == 1


def test_the_plugin_permissions() -> None:
    from kelpye.interfaces.runtime.agent_permissions import Glob
    from kelpye_core_plugins.annotations import AnnotationsPlugin
    from kelpye_core_plugins.annotations.interfaces.commands import annotations_walkthrough_load

    perms = AnnotationsPlugin.agent_permissions
    assert perms[Glob("agent-annotations-*")] == "allow" and perms[Glob("annotations-*")] == "allow"
    assert perms[annotations_walkthrough_save] == "prompt" and perms[annotations_walkthrough_load] == "prompt"
    assert annotations_walkthrough_stop.name.startswith("annotations-")


@async_test
async def test_permissions_decide_as_declared(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        decide = e.api.agent_permissions.decide
        assert decide(AGENT_ADD).policy == "allow" and decide(AGENT_LIST).policy == "allow"
        assert decide(annotations_clear.name).policy == "allow" and decide(annotations_walkthrough_stop.name).policy == "allow"
        assert decide(annotations_walkthrough_save.name).policy == "prompt" and decide("annotations-walkthrough-load").policy == "prompt"
