"""Answering ``session/request_permission`` (acp/permissions.py): once
options only, never ``*_always``; cancelled when nothing fits."""

from __future__ import annotations

import pytest
from acp import schema

from kelpye.implementations.acp.permissions import is_kelpye_tool, response
from kelpye.interfaces.runtime.agent_sessions import PermissionOutcome

ALL = [schema.PermissionOption(option_id=k, name=k, kind=k)
       for k in ("allow_always", "allow_once", "reject_always", "reject_once")]


def chosen(outcome: PermissionOutcome, options: list[schema.PermissionOption] = ALL) -> str:
    got = response(outcome, options).outcome
    return got.option_id if isinstance(got, schema.AllowedOutcome) else got.outcome


@pytest.mark.security
@pytest.mark.parametrize("outcome", list(PermissionOutcome))
def test_an_outcome_picks_a_once_option_or_cancels(outcome: PermissionOutcome) -> None:
    expected = {PermissionOutcome.POLICY_DENIED: "reject_once", PermissionOutcome.REFUSED: "reject_once",
                PermissionOutcome.NOT_ASKED: "reject_once", PermissionOutcome.CANCELLED: "cancelled"}
    assert chosen(outcome) == expected.get(outcome, "allow_once")


@pytest.mark.security
def test_without_a_once_option_the_answer_is_cancelled() -> None:
    always = [o for o in ALL if o.kind.endswith("always")]
    assert chosen(PermissionOutcome.POLICY_ALLOWED, always) == "cancelled"
    assert chosen(PermissionOutcome.REFUSED, always) == "cancelled"


def test_kelpyes_own_tools_are_recognised_by_their_mcp_names() -> None:
    def call(**fields: object) -> schema.ToolCallUpdate:
        return schema.ToolCallUpdate(tool_call_id="c", **fields)  # type: ignore[arg-type]

    assert is_kelpye_tool(call(title="mcp__kelpye__agent-view"))
    assert is_kelpye_tool(call(title="agent-view (kelpye MCP Server)"))
    assert is_kelpye_tool(call(field_meta={"claudeCode": {"toolName": "mcp__kelpye__agent-view"}}))
    assert not is_kelpye_tool(call(title="run mcp__kelpye__agent-view"))
    assert not is_kelpye_tool(call(title="mcp__kelpyes__x"))
    assert not is_kelpye_tool(call(title="Edit m.py"))
