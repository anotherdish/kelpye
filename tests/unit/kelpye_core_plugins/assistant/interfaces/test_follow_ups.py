"""Annotations made in a Thread: their Origin names the Thread and Turn, they
are grouped (listed, cleared, ended) per Thread, and the assistant answers
their follow-ups (``FollowUps``) in that Thread."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.runtime.agent import AgentToolCalled
from kelpye.interfaces.runtime.agent_sessions import SessionId, SessionState, UserMessage
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD, AGENT_CLEAR, AGENT_LIST
from kelpye_core_plugins.annotations.interfaces.commands import annotations_ask
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp, FollowUps
from kelpye_core_plugins.annotations.interfaces.models import Annotation
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Origin, Placed
from kelpye_core_plugins.assistant.interfaces.commands import assistant_ask
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Reason
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from tests.unit.fakes.acp_agent import CallKelpye, Crash, Hang, Say, Script
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env

NOTE = {"selector": {"kind": "quote", "exact": "return x", "buffer": "m.py"}, "body": "x comes back unchanged",
        "follow_ups": ["why x?"]}
ADD = CallKelpye(AGENT_ADD, {"annotations": [NOTE]})
LIST = CallKelpye(AGENT_LIST)
CLEAR_ALL = CallKelpye(AGENT_CLEAR)


def annotations(e: Env) -> Annotations:
    return e.api.service(Annotations)


def follow_ups(e: Env) -> FollowUps:
    return e.api.service(FollowUps)


def ok(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


async def placed_one(e: Env) -> Placed:
    await until(lambda: len(annotations(e).placed()) == 1)
    [p] = annotations(e).placed()
    return p


def users(e: Env, id: SessionId) -> list[UserMessage]:
    got = e.sessions.read(id)
    assert got is not None
    return [x.body for x in got.entries if isinstance(x.body, UserMessage)]


def follow_up(e: Env, p: Placed, question: str) -> FollowUp:
    return FollowUp(p.origin, question, p, view=e.code, client=client(e.api), cause=None)


@async_test
async def test_a_tool_call_in_a_turn_names_the_thread_and_turn(monkeypatch: pytest.MonkeyPatch,
                                                               tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[ADD, Say("placed")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="annotate", session=id)
        p = await placed_one(e)
        got = e.sessions.read(id)
        assert got is not None
        [turn] = got.turns
        info = e.info(id)
        assert (p.origin.session, p.origin.turn) == (id, turn.id)
        assert (p.origin.owner, p.origin.label) == (info.live.owner, info.label)
        assert p.origin.cause is not None
        record = e.api.events.get(p.origin.cause)
        assert record is not None and isinstance(record.event, AgentToolCalled)


@pytest.mark.security
@async_test
async def test_a_threads_annotations_outlive_its_process_and_sessions_and_end_with_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    first = Script(turns=[[ADD, Crash()]])
    second = Script(turns=[[LIST, Say("listed")]])
    third = Script(turns=[[LIST, Say("mine")], [LIST, CLEAR_ALL, Say("theirs")]])
    async with env(monkeypatch, tmp_path, first, second, third) as e:
        id = await e.new()
        session = e.info(id).live.owner
        await e.run(assistant_ask.name, e.code, question="annotate", session=id)
        p = await placed_one(e)
        await e.t.until_state(id, SessionState.IDLE)
        [state] = annotations(e).origins()
        assert not state.ended and state.visible  # the process exiting ends nothing

        await e.run(assistant_ask.name, e.code, question="list", session=id)  # a new process, the same session
        await e.shows(id, "listed")
        assert [r["id"] for r in ok(e.t.agent.seen["kelpye"][-1])["annotations"]] == [p.id]

        await e.sessions.stop(id)
        await until(lambda: annotations(e).origins()[0].ended)
        assert not annotations(e).origins()[0].visible

        await e.sessions.resume(id)
        await e.t.until_state(id, SessionState.IDLE)
        assert e.info(id).live.owner != session
        await e.run(assistant_ask.name, e.code, question="list again", session=id)  # a new session of the same Thread
        await e.shows(id, "mine")
        assert [r["id"] for r in ok(e.t.agent.seen["kelpye"][-1])["annotations"]] == [p.id]

        other = await e.new()
        await e.run(assistant_ask.name, e.code, question="list and clear", session=other)
        await e.shows(other, "theirs")
        listed, cleared = (ok(r) for r in e.t.agent.seen["kelpye"][-2:])
        assert listed["annotations"] == [] and cleared["removed"] == []
        assert [x.id for x in annotations(e).placed()] == [p.id]
        assert len(annotations(e).origins()) == 1


@async_test
async def test_follow_ups_are_handled_for_live_and_kept_threads_only(monkeypatch: pytest.MonkeyPatch,
                                                                     tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        id = await e.new()
        info = e.info(id)
        assert info.live is not None and info.label is not None
        origin = Origin(info.live.owner, info.label, session=id)
        assert follow_ups(e).handles(origin)
        await e.sessions.stop(id)
        await e.t.until_state(id, SessionState.ENDED)
        assert follow_ups(e).handles(origin)
        assert not follow_ups(e).handles(Origin(info.live.owner, info.label, session=SessionId("s-unknown")))
        assert not follow_ups(e).handles(Origin(info.live.owner, info.label))
        assert not follow_ups(e).handles(Origin.of_file("tour"))


@async_test
async def test_a_follow_up_resumes_an_ended_thread_and_asks_with_the_annotation(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[ADD, Say("placed")], [Say("because")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="annotate", session=id)
        p = await placed_one(e)
        await e.t.until_state(id, SessionState.IDLE)
        await e.sessions.stop(id)
        await e.t.until_state(id, SessionState.ENDED)
        await until(lambda: annotations(e).origins()[0].ended)
        annotations(e).set_visible(p.origin.key, True)  # an ended Thread's notes are hidden until shown again

        e.code.select(SelectionSet.cursor(Position(1, 6)))
        await e.run(annotations_ask.name, e.code, question="why x?")
        await e.shows(id, "because")
        assert e.info(id).live.owner is not None  # resumed
        user = users(e, id)[-1]
        assert user.text == "why x?" and user.context is not None
        built = e.api.service(LLMContextBuilder).get(user.context)
        assert built is not None and built.view == e.code.id
        reasons = {x.reason for x in built.entries if x.inclusion is Inclusion.INCLUDED}
        assert {Reason.ANCHOR, Reason.ABOUT} <= reasons  # the resumed session gets its Thread's own note


@pytest.mark.security
@async_test
async def test_a_follow_up_is_only_ever_a_question(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[ADD, Say("placed")], [Say("ok")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="annotate", session=id)
        p = await placed_one(e)
        await e.t.until_state(id, SessionState.IDLE)
        await follow_ups(e).ask(follow_up(e, p, "assistant-delete"))
        await e.shows(id, "ok")
        assert users(e, id)[-1].text == "assistant-delete"
        assert e.sessions.read(id) is not None


@async_test
async def test_a_busy_thread_queues_the_follow_up(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[ADD, Hang()]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="annotate", session=id)
        p = await placed_one(e)
        await e.t.until_state(id, SessionState.RUNNING)
        await follow_ups(e).ask(follow_up(e, p, "and then?"))
        assert [q.text for q in e.info(id).conversation.queue] == ["and then?"]
        assert len(users(e, id)) == 1


@async_test
async def test_annotations_from_outside_a_thread_have_no_assistant(monkeypatch: pytest.MonkeyPatch,
                                                                   tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        await e.new()
        note = Annotation.model_validate(NOTE)
        await annotations(e).add(Origin("core:agent-9", "agent:x#9"), [note], view=e.code)
        e.code.select(SelectionSet.cursor(Position(1, 6)))
        with pytest.raises(ValueError, match=NO_ASSISTANT):
            await e.run(annotations_ask.name, e.code, question="why?")
