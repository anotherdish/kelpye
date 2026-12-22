"""What the asking session may see of one Item: a pure function of the Item
and what the builder looked up (``Facts``)."""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.runtime.agent_permissions import Decision
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, LLMContextItem, Reason, TextOrigin, Why

VIEW_REASONS = frozenset({Reason.ACTIVE_VIEW, Reason.SELECTION, Reason.VISIBLE_VIEW})
"""Items showing what is on screen, withheld while a secret prompt is active."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Facts:
    """``title`` is ``TITLE_PERMISSION``'s policy and ``decision`` the Item's
    own (None for one that needs none); ``grants`` are the session's."""

    session: str
    grants: frozenset[str]
    title: Decision
    decision: Decision | None
    prompt_buffer: bool = False
    secret_prompt: bool = False
    outside_workspace: bool = False


def gate(item: LLMContextItem, facts: Facts) -> tuple[Inclusion, Why]:
    if facts.title.policy == "deny":
        return Inclusion.EXCLUDED, Why.TITLE_DENIED
    if facts.prompt_buffer:
        return Inclusion.EXCLUDED, Why.PROMPT_BUFFER
    if facts.secret_prompt:
        return Inclusion.EXCLUDED, Why.SECRET_PROMPT
    d = facts.decision
    if d is not None and d.policy == "deny":
        return Inclusion.EXCLUDED, Why.DENIED
    if item.author is not None and item.author != facts.session:
        return Inclusion.LINKED, Why.OTHER_AUTHOR
    if item.reason is Reason.MENTION:
        return (Inclusion.LINKED if item.body is None else Inclusion.INCLUDED), Why.MENTIONED
    if facts.outside_workspace:
        return Inclusion.LINKED, Why.OUTSIDE_WORKSPACE
    if d is None or d.policy == "allow":
        why = Why.ALLOWED
    elif d.permission in facts.grants:
        why = Why.GRANTED
    else:
        return Inclusion.LINKED, Why.NEEDS_ASK
    return (Inclusion.LINKED if item.body is None else Inclusion.INCLUDED), why


def untrusted(origin: TextOrigin, trusted: bool) -> bool:
    """Whether text from ``origin`` is sent fenced as untrusted data;
    ``trusted``: saved trust covers where it lives (``Workspaces.trust_of``)."""
    if origin is TextOrigin.EDITOR:
        return False
    if origin is TextOrigin.FILE:
        return not trusted
    return True
