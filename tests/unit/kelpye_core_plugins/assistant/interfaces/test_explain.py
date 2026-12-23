"""``assistant-explain-at-point``: asks the current Thread to explain the
selection or the word at point, and places the answer as an annotation on
that exact occurrence once the turn ends."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent import TurnStarted
from kelpye.interfaces.runtime.agent_threads import ThreadId, ThreadState, UserMessage
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.annotations.interfaces.models import MAX_BODY
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Placed
from kelpye_core_plugins.assistant.interfaces import DEFAULT_AGENT
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant_cancel,
    assistant_explain_at_point,
    assistant_stop,
)
from tests.unit.fakes.acp_agent import Hang, Say, Script, Stop
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env


def placed(e: Env) -> list[Placed]:
    return list(e.api.service(Annotations).placed())


def users(e: Env, id: ThreadId) -> list[str]:
    got = e.threads.get(id)
    assert got is not None
    return [x.body.text for x in got.entries if isinstance(x.body, UserMessage)]


def pending(e: Env) -> int:
    return len(e.assistant.explains.pending)  # type: ignore[attr-defined]


async def explained(e: Env) -> Placed:
    await until(lambda: len(placed(e)) == 1)
    [p] = placed(e)
    return p


@async_test
async def test_the_word_at_point_is_explained_on_that_exact_occurrence(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("The argument, returned unchanged.")]])) as e:
        id = await e.new()
        e.code.select(SelectionSet.cursor(Position(1, 11)))  # the second "x", in "return x"
        await e.run(assistant_explain_at_point.name, e.code)
        assert users(e, id) == ["Explain x"]
        p = await explained(e)
        assert p.resolution.range == Range(Position(1, 11), Position(1, 12))
        assert p.annotation.body == "The argument, returned unchanged."
        assert p.annotation.label == "explain" and p.annotation.follow_ups == ()
        got = e.threads.get(id)
        assert got is not None
        [turn] = got.turns
        info = e.info(id)
        assert (p.origin.owner, p.origin.label, p.origin.thread, p.origin.turn) == (
            info.session, info.label, id, turn.id)
        assert p.origin.cause is not None
        record = e.api.events.get(p.origin.cause)
        assert record is not None and isinstance(record.event, TurnStarted) and record.event.turn == turn.id
        assert e.code.selections.main.head == Position(1, 11)
        await until(lambda: any(f.buffer.name.startswith("*annotation*") for f in client(e.api).layout.floats()))
        assert pending(e) == 0


@async_test
async def test_a_selection_is_explained_as_selected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("A call.")]])) as e:
        id = await e.new()
        e.code.select(SelectionSet((Selection(Position(0, 4), Position(0, 8)),)))
        await e.run(assistant_explain_at_point.name, e.code)
        assert users(e, id) == ["Explain f(x)"]
        p = await explained(e)
        assert p.resolution.range == Range(Position(0, 4), Position(0, 8))


@async_test
async def test_nothing_at_point_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        id = await e.new()
        e.code.select(SelectionSet.cursor(Position(2, 0)))
        with pytest.raises(ValueError, match="nothing to explain"):
            await e.run(assistant_explain_at_point.name, e.code)
        assert users(e, id) == []


@async_test
async def test_with_no_thread_it_offers_to_start_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("A function.")]]),
                   then=lambda api: api.values.set(DEFAULT_AGENT, "fake")) as e:
        e.code.select(SelectionSet.cursor(Position(0, 4)))
        task = asyncio.ensure_future(e.run(assistant_explain_at_point.name, e.code))
        await until(lambda: client(e.api).prompt.active is not None)
        await e.d.type("yes")
        await e.d.press("RET")
        await task
        [info] = e.threads.threads()
        assert users(e, info.id) == ["Explain f"]
        assert (await explained(e)).annotation.body == "A function."


@async_test
async def test_a_long_answer_is_cut_with_a_pointer_to_the_buffer(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("word " * 3000)]])) as e:
        await e.new()
        e.code.select(SelectionSet.cursor(Position(0, 4)))
        await e.run(assistant_explain_at_point.name, e.code)
        body = (await explained(e)).annotation.body
        assert len(body) <= MAX_BODY and body.startswith("word word") and body.endswith("… see assistant buffer")


@async_test
async def test_a_turn_that_doesnt_end_normally_places_nothing(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Hang()], [Say("no"), Stop("refusal")]])) as e:
        id = await e.new()
        e.code.select(SelectionSet.cursor(Position(0, 4)))
        await e.run(assistant_explain_at_point.name, e.code)
        await until(lambda: bool(e.t.agent.seen["prompt"]))
        await e.run(assistant_cancel.name, thread=id)
        await e.t.until_state(id, ThreadState.IDLE)
        await e.run(assistant_explain_at_point.name, e.code)
        await e.shows(id, "no")
        await e.t.until_state(id, ThreadState.IDLE)
        await asyncio.sleep(0.05)
        assert placed(e) == [] and pending(e) == 0


@async_test
async def test_closing_the_thread_mid_turn_places_nothing(monkeypatch: pytest.MonkeyPatch,
                                                          tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as e:
        id = await e.new()
        e.code.select(SelectionSet.cursor(Position(0, 4)))
        await e.run(assistant_explain_at_point.name, e.code)
        await e.t.until_state(id, ThreadState.RUNNING)
        await e.run(assistant_stop.name, thread=id)
        await e.t.until_state(id, ThreadState.ENDED)
        await asyncio.sleep(0.05)
        assert placed(e) == [] and pending(e) == 0
