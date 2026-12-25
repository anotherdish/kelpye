"""Folding a backend's updates into a conversation's entries (conversations/model.py)."""

from __future__ import annotations

from typing import Any

from kelpye.implementations.conversations.backend import ToolPatch
from kelpye.implementations.conversations.model import ConversationModel
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_sessions import (
    AgentMessage,
    EntryKind,
    Plan,
    PlanItem,
    SessionId,
    StopReason,
    Thought,
    ToolCall,
    ToolKind,
    ToolLocation,
    ToolStatus,
    Turn,
    TurnId,
)
from kelpye.interfaces.runtime.content import TextPart


def model() -> tuple[ConversationModel, list[Any]]:
    changes: list[Any] = []
    m = ConversationModel(SessionId("s000000000001"), "fake", Location.parse("/ws"), 0.0,
                    lambda _, entries, turns: changes.append((entries, turns)))
    m.begin(Turn(TurnId("u1"), 0.0))
    return m, changes


def bodies(m: ConversationModel) -> list[Any]:
    return [e.body for e in m.entries.values()]


def test_a_tool_call_then_a_partial_update_patches_only_what_was_sent() -> None:
    m, _ = model()
    m.tool(ToolPatch("c1", ToolKind.EDIT, "Edit m.py", ToolStatus.PENDING, (ToolLocation("/ws/m.py", 3),)))
    m.tool(ToolPatch("c1", status=ToolStatus.IN_PROGRESS))
    m.tool(ToolPatch("c1", content=(TextPart("done"),), status=ToolStatus.COMPLETED))
    assert bodies(m) == [ToolCall("c1", ToolKind.EDIT, "Edit m.py", ToolStatus.COMPLETED,
                                  (ToolLocation("/ws/m.py", 3),), (TextPart("done"),))]


def test_an_update_for_an_unseen_call_starts_it() -> None:
    m, _ = model()
    m.tool(ToolPatch("c9", status=ToolStatus.IN_PROGRESS))
    assert bodies(m) == [ToolCall("c9", ToolKind.OTHER, "", ToolStatus.IN_PROGRESS)]


def test_chunks_of_one_message_append_and_anything_between_starts_a_new_one() -> None:
    m, changes = model()
    m.message(EntryKind.AGENT_MESSAGE, "Hel")
    m.message(EntryKind.AGENT_MESSAGE, "lo")
    m.message(EntryKind.THOUGHT, "hmm")
    m.message(EntryKind.AGENT_MESSAGE, "Bye")
    m.message(EntryKind.AGENT_MESSAGE, "!", message_id="m2")
    assert bodies(m) == [AgentMessage("Hello"), Thought("hmm"), AgentMessage("Bye"), AgentMessage("!")]
    assert len(m.entries) == 4 and len(changes) == 1 + 5  # the turn, then every chunk


def test_a_turns_plan_is_replaced_whole_and_a_new_turn_gets_its_own() -> None:
    m, _ = model()
    m.plan([PlanItem("a", False)])
    m.plan([PlanItem("a", True), PlanItem("b", False)])
    m.end(StopReason.END_TURN)
    m.begin(Turn(TurnId("u2"), 1.0))
    m.plan([PlanItem("c", False)])
    assert bodies(m) == [Plan((PlanItem("a", True), PlanItem("b", False))), Plan((PlanItem("c", False),))]


def test_a_cancelled_turn_cancels_its_unfinished_tool_calls() -> None:
    m, _ = model()
    m.tool(ToolPatch("c1", ToolKind.READ, "r", ToolStatus.COMPLETED))
    m.tool(ToolPatch("c2", ToolKind.EXECUTE, "x", ToolStatus.IN_PROGRESS))
    turn = m.end(StopReason.CANCELLED)
    assert turn is not None and turn.stop is StopReason.CANCELLED and turn.ended is not None
    assert [b.status for b in bodies(m)] == [ToolStatus.COMPLETED, ToolStatus.CANCELLED]
    assert m.turn is None
