"""Typing in an assistant Buffer and browsing it (``LIVE_INPUT``, ``console-browse``)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent_sessions import SessionId, UserMessage
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.assistant.interfaces import ASSISTANT
from kelpye_core_plugins.assistant.interfaces.commands import assistant_ask
from kelpye_core_plugins.console.interfaces.commands import console_paste
from kelpye_core_plugins.editing.interfaces.commands import clipboard_paste, undo
from kelpye_core_plugins.evil.interfaces import NORMAL
from tests.unit.fakes.acp_agent import Say, Script
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env


@asynccontextmanager
async def thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *questions: str) -> AsyncIterator[tuple[Env, SessionId, View]]:
    """A focused Thread already asked ``questions``, each answered ``answer <n>``."""
    turns = [[Say(f"answer {n}")] for n in range(max(len(questions), 1))]
    async with env(monkeypatch, tmp_path, Script(turns=[*turns, [Say("last")]])) as e:
        id = await e.new()
        for n, q in enumerate(questions):
            await e.run(assistant_ask.name, e.code, question=q)
            await e.shows(id, f"answer {n}")
            await until(lambda: "idle" in e.info(id).state.value)
        v = e.view_of(id)
        client(e.api).layout.focus(v)
        yield e, id, v


def draft(e: Env, id: SessionId) -> str:
    t = e.assistant.views[id].transcript  # type: ignore[attr-defined]
    assert t is not None
    return t.input_text()


@async_test
async def test_you_type_at_once_and_ret_sends(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        assert LIVE_INPUT in v.types
        await e.d.type("quit it")
        await e.d.press("C-j")
        await e.d.type("two")
        await e.d.press("S-RET")
        await e.d.type("three")
        assert draft(e, id) == "quit it\ntwo\nthree"
        await e.d.press("RET")
        await until(lambda: any(isinstance(x.body, UserMessage) and x.body.text == "quit it\ntwo\nthree"
                                for x in e.assistant.view(id).entries.values()))  # type: ignore[attr-defined]
        assert draft(e, id) == "" and LIVE_INPUT in v.types


@async_test
async def test_up_and_down_move_in_the_draft_then_recall(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, "one", "two") as (e, id, _v):
        await e.d.type("a")
        await e.d.press("C-j")
        await e.d.type("b")
        await e.d.press("<up>")
        assert draft(e, id) == "a\nb"
        seen = []
        for key in ("<up>", "<up>", "<up>", "<down>", "<down>", "<down>"):
            await e.d.press(key)
            seen.append(draft(e, id))
        assert seen == ["two", "one", "one", "two", "a\nb", "a\nb"]


@async_test
async def test_esc_browses_and_nothing_there_changes_the_draft(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, "one") as (e, id, v):
        await e.d.type("keep me")
        await e.d.press("ESC")
        assert NORMAL in v.types
        text = e.text(id)
        for keys in ("x", "d d", "D", "c w", "r z", "~", "J", "p", "u", "g u u", "V d", "v c", "g i", "g g d G"):
            await e.d.press(keys)
            assert e.text(id) == text, keys
            assert (NORMAL in v.types) != (LIVE_INPUT in v.types), keys
            if LIVE_INPUT in v.types:
                await e.d.press("ESC")
        await e.d.press("g g y y")
        await e.d.press("i")
        assert LIVE_INPUT in v.types
        await e.d.type("!")
        assert draft(e, id) == "keep me!"


@async_test
async def test_undo_survives_browsing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("ab")
        await e.d.press("ESC")
        await e.d.press("A")
        await e.d.press("C-/")
        assert draft(e, id) != "ab"


@async_test
async def test_i_and_a_go_back_to_where_the_cursor_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("abc")
        await e.d.press("ESC")
        await e.d.press("i")
        await e.d.type("-")
        assert draft(e, id) == "ab-c"
        await e.d.press("ESC")
        await e.d.press("a")
        await e.d.type("+")
        assert draft(e, id) == "ab-c+"


@async_test
async def test_the_cursor_stays_in_the_input_while_typing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, "one") as (e, id, v):
        await e.d.type("b")
        await e.d.press("<left> <left> <left>")
        await e.d.type("a")
        assert draft(e, id) == "ab"
        v.select(SelectionSet.cursor(Position(0, 0)))
        await until(lambda: v.selections.main.head.line > 0)


@async_test
async def test_a_paste_while_typing_keeps_its_lines_and_sends_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        await e.d.type("see ")
        e.d.clipboard = "one\ntwo\n"
        await e.run(clipboard_paste.name, v)
        await e.d.type("!")
        assert draft(e, id) == "see one\ntwo\n!"
        assert not e.assistant.view(id).entries  # type: ignore[attr-defined]


@async_test
@pytest.mark.parametrize(("after", "want"), [(True, "abXY!c"), (False, "aXY!bc")])
async def test_pasting_while_browsing_types_again_there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, after: bool,
                                                        want: str) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        await e.d.type("abc")
        await e.d.press("<left> <left> ESC")  # on b
        e.d.clipboard = "XY"
        await e.run(console_paste.name, v, after=after)
        assert LIVE_INPUT in v.types
        await e.d.type("!")
        assert draft(e, id) == want


@async_test
async def test_pasting_from_the_transcript_goes_to_the_drafts_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, "one") as (e, id, v):
        await e.d.type("ab")
        await e.d.press("ESC g g")
        e.d.clipboard = "X"
        await e.run(console_paste.name, v, after=False)
        assert draft(e, id) == "abX"


@async_test
async def test_a_paste_takes_a_register_and_a_count(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        e.api.in_scope(ASSISTANT & NORMAL).keymap.bind(KeyBind("<f5>", console_paste))
        await e.d.type("abc")
        await e.d.press('ESC " q y l')  # c
        e.d.clipboard = "not this"
        await e.d.press('" q 3 <f5>')
        assert draft(e, id) == "abcccc"
        await e.run(undo.name, v)
        assert draft(e, id) == "abc"
