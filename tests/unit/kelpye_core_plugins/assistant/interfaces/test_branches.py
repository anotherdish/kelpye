"""Rewinding a Thread, and the Buffer of its branches."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent_sessions import SessionId, SessionState
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.interfaces import BRANCHES
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant_branches_show,
    assistant_turn_goto,
    assistant_turns_list,
)
from tests.unit.fakes.acp_agent import Hang, Say, Script
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env
from tests.unit.kelpye_core_plugins.assistant.interfaces.test_mentions import draft


def branching() -> Script:
    """A fresh one each time: a Script's turns are used up."""
    return Script(cursors=True, resume=True, turns=[[Say(f"answer {n}")] for n in range(1, 9)])


@asynccontextmanager
async def thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: Script | None = None,
                 asked: tuple[str, ...] = ("first", "second", "third")) -> AsyncIterator[tuple[Env, SessionId]]:
    async with env(monkeypatch, tmp_path, script or branching()) as e:
        id = await e.new()
        for text in asked:
            await ask(e, id, text)
        yield e, id


async def ask(e: Env, id: SessionId, text: str) -> None:
    n = e.info(id).conversation.turns
    await e.type_input(id, text)
    await e.d.press("RET")
    await until(lambda: e.info(id).conversation.turns == n + 1 and e.info(id).state is SessionState.IDLE)
    await until(lambda: e.assistant.views[id].info == e.info(id))  # type: ignore[attr-defined]


async def turns(e: Env, id: SessionId) -> list[dict[str, object]]:
    return await e.run(assistant_turns_list.name, session=id)


async def tree(e: Env, id: SessionId) -> View:
    await e.run(assistant_branches_show.name, session=id)
    v = client(e.api).layout.active
    assert v.buffer.type.is_a(BRANCHES)
    return v


def shape(v: View) -> list[str]:
    """Each line without its time and notes."""
    return [line.split(" · ")[0] for line in str(v.buffer.text).split("\n")]


@async_test
async def test_rewinding_puts_the_message_back_to_edit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id):
        client(e.api).layout.focus(e.view_of(id))
        await e.d.press("ESC SPC a r")
        await until(lambda: client(e.api).layout.active.prompt)
        await e.d.type("second")
        await e.d.press("RET")
        await until(lambda: draft(e, id) == "second")
        text = e.text(id)
        assert "answer 1" in text and "answer 2" not in text and "third" not in text and "you went back" in text
        await e.d.press("ESC A")
        await e.d.type(" try")
        await e.d.press("RET")
        await until(lambda: "answer 4" in e.text(id))
        assert "second try" in e.text(id) and "you went back" not in e.text(id)
        assert e.t.agent.seen["fork"] == [("s1", "after:1")]


@async_test
async def test_a_draft_is_kept_when_rewinding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id):
        await e.type_input(id, "my draft")
        await e.run(assistant_turn_goto.name, turn="u2", before=True, session=id)
        assert draft(e, id) == "my draft" and "answer 2" not in e.text(id)


@async_test
async def test_the_tree_shows_branches_and_goes_to_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id):
        await e.run(assistant_turn_goto.name, turn="u1", session=id)
        await ask(e, id, "other")
        v = await tree(e, id)
        assert shape(v) == ["● start", "● first", "├─○ second", "│ ○ third", "└─● other"]
        assert v.selections.main.head.line == 4 and "you are here" in v.buffer.text.line(4)
        await e.d.press("k TAB")
        await until(lambda: "answer 3" in str(v.buffer.text))
        assert v.selections.main.head.line == 3
        await e.d.press("RET")
        await until(lambda: "answer 3" in e.text(id))
        assert "other" not in e.text(id) and client(e.api).layout.active is e.view_of(id)
        await ask(e, id, "fourth")
        assert e.t.agent.seen["resume"] and len(e.t.agent.seen["fork"]) == 1
        assert [t["id"] for t in await turns(e, id) if t["current"]] == ["u1", "u2", "u3", "u5"]


@async_test
async def test_turns_are_listed_as_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, asked=("first", "second")) as (e, id):
        await e.run(assistant_turn_goto.name, turn="u1", session=id)
        assert all(t["files"] is None for t in await turns(e, id))
        got = [(t["id"], t["parent"], t["asked"], t["answered"], t["current"], t["head"], t["can_continue"])
               for t in await turns(e, id)]
        assert got == [("u1", None, "first", "answer 1", True, True, True),
                       ("u2", "u1", "second", "answer 2", False, False, True)]


@async_test
async def test_an_agent_that_cant_branch_is_said_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Say("a")], [Say("b")], [Hang()]])
    async with thread(monkeypatch, tmp_path, script, ("first", "second")) as (e, id):
        with pytest.raises(ValueError, match="can't continue from there"):
            await e.run(assistant_turn_goto.name, turn="u1", session=id)
        with pytest.raises(ValueError, match="no turn"):
            await e.run(assistant_turn_goto.name, turn="u9", session=id)
        assert "can't continue from here" in (await tree(e, id)).buffer.text.line(1)
        await e.type_input(id, "third")
        await e.d.press("RET")
        await until(lambda: e.info(id).state is SessionState.RUNNING)
        with pytest.raises(ValueError, match="cancel it first"):
            await e.run(assistant_turn_goto.name, turn="u2", session=id)


@async_test
async def test_a_deleted_threads_tree_closes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, asked=("first",)) as (e, id):
        b = (await tree(e, id)).buffer
        await e.sessions.delete(id)
        await until(lambda: e.api.buffers.get(b.id) is None)
