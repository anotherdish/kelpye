"""Thread models (runtime/agent_sessions.py): protocol enums are open, and
agent-given titles are cleaned when a model is built."""

from __future__ import annotations

import pytest

from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS
from kelpye.interfaces.runtime.agent_sessions import (
    MAX_TITLE,
    AcpSessionInfo,
    AgentOption,
    NoticeLevel,
    OptionChoice,
    PermissionAsk,
    PlanPriority,
    Prompt,
    StopReason,
    ToolCall,
    ToolKind,
    ToolStatus,
    clean_title,
    permission_of,
)
from kelpye.interfaces.runtime.content import TextPart


@pytest.mark.parametrize("enum", [ToolKind, ToolStatus, StopReason, NoticeLevel, PlanPriority])
def test_an_unknown_protocol_value_is_other(enum: type) -> None:
    assert enum("from-a-newer-protocol") is enum.OTHER
    assert all(enum(m.value) is m for m in enum)


def test_every_tool_kind_has_its_acp_permission() -> None:
    assert [permission_of(k) for k in ToolKind] == [p.name for p in ACP_PERMISSIONS]
    assert permission_of(ToolKind.SWITCH_MODE) == "acp-switch-mode"


@pytest.mark.security
def test_titles_lose_control_and_bidi_characters_and_are_cut() -> None:
    assert clean_title("a\u202eb\u2066c\x1b[31m\nd\u200b  e\u2028f") == "abc[31m d e f"
    long = clean_title("x" * 1000)
    assert len(long) == MAX_TITLE and long.endswith("...")
    for made in (ToolCall("c", ToolKind.READ, "re\u202ead", ToolStatus.PENDING), PermissionAsk(None, "acp-read", "re\u202ead"),
                 AgentOption("m", "re\u202ead", "x"), OptionChoice("x", "re\u202ead"), AcpSessionInfo("s", "/", "re\u202ead")):
        assert getattr(made, "title", None) == "read" or getattr(made, "name", None) == "read"


def test_a_plain_prompt_is_its_text() -> None:
    assert Prompt.plain("hi") == Prompt((TextPart("hi"),), "hi")
