"""Gating: what each Item's Permission, author and place let the asking
session see. Pure, so table-tested."""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.config.scope import Provenance
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent_permissions import Decision, Policy
from kelpye_core_plugins.llmcontext.implementations.gate import Facts, gate, untrusted
from kelpye_core_plugins.llmcontext.interfaces import TITLE_PERMISSION
from kelpye_core_plugins.llmcontext.interfaces.models import (
    Inclusion,
    LLMContextItem,
    Priority,
    Reason,
    Target,
    TextOrigin,
    Why,
)

ME = "core:agent-1"
FILE = Provenance("user", None, file="init.py")
PERMISSION = "agent-buffer-read"


def decision(policy: Policy, permission: str = PERMISSION) -> Decision:
    return Decision(permission, policy, permission, FILE)


def item(*, permission: str | None = PERMISSION, body: str | None = "text", author: str | None = None,
         reason: Reason = Reason.ACTIVE_VIEW) -> LLMContextItem:
    return LLMContextItem(reason=reason, priority=Priority.HIGH, title="m.py",
                          target=Target(Location(LOCAL, PurePosixPath("/p/m.py"))), permission=permission,
                          body=body, author=author)


def facts(policy: Policy | None = "allow", *, grants: frozenset[str] = frozenset(), title: Policy = "allow",
          **kw: bool) -> Facts:
    return Facts(session=ME, grants=grants, title=decision(title, TITLE_PERMISSION),
                 decision=decision(policy) if policy is not None else None, **kw)


@pytest.mark.parametrize(("policy", "grants", "expected"), [
    ("allow", frozenset(), (Inclusion.INCLUDED, Why.ALLOWED)),
    ("prompt", frozenset({PERMISSION}), (Inclusion.INCLUDED, Why.GRANTED)),
    ("prompt", frozenset(), (Inclusion.LINKED, Why.NEEDS_ASK)),
    ("deny", frozenset(), (Inclusion.EXCLUDED, Why.DENIED)),
    ("deny", frozenset({PERMISSION}), (Inclusion.EXCLUDED, Why.DENIED)),
])
def test_permission_table(policy: Policy, grants: frozenset[str], expected: tuple[Inclusion, Why]) -> None:
    assert gate(item(), facts(policy, grants=grants)) == expected


def test_the_deciding_key_and_file_come_with_the_facts() -> None:
    f = facts("deny")
    assert f.decision is not None and (f.decision.key, f.decision.provenance) == (PERMISSION, FILE)


def test_no_permission_is_the_users_own_configuration() -> None:
    assert gate(item(permission=None), facts(None)) == (Inclusion.INCLUDED, Why.ALLOWED)


def test_link_only_items_are_linked_when_allowed() -> None:
    assert gate(item(body=None), facts("allow")) == (Inclusion.LINKED, Why.ALLOWED)
    assert gate(item(body=None), facts("prompt", grants=frozenset({PERMISSION}))) == (Inclusion.LINKED, Why.GRANTED)


@pytest.mark.parametrize("policy", ["allow", "prompt", "deny"])
def test_a_denied_title_permission_excludes_everything(policy: Policy) -> None:
    assert gate(item(), facts(policy, title="deny")) == (Inclusion.EXCLUDED, Why.TITLE_DENIED)
    assert gate(item(permission=None), facts(None, title="deny")) == (Inclusion.EXCLUDED, Why.TITLE_DENIED)


def test_another_sessions_text_is_only_linked_and_its_own_is_gated_normally() -> None:
    assert gate(item(author="core:agent-2"), facts("allow")) == (Inclusion.LINKED, Why.OTHER_AUTHOR)
    assert gate(item(author="core:agent-2"), facts("deny")) == (Inclusion.EXCLUDED, Why.DENIED)
    assert gate(item(author=ME), facts("allow")) == (Inclusion.INCLUDED, Why.ALLOWED)
    assert gate(item(author=ME), facts("prompt")) == (Inclusion.LINKED, Why.NEEDS_ASK)


@pytest.mark.parametrize(("origin", "trusted", "expected"), [
    (TextOrigin.EDITOR, False, False),
    (TextOrigin.FILE, True, False),
    (TextOrigin.FILE, False, True),
    (TextOrigin.PROGRAM, True, True),
    (TextOrigin.WEB, True, True),
    (TextOrigin.AGENT, True, True),
])
def test_untrusted_by_origin_and_workspace(origin: TextOrigin, trusted: bool, expected: bool) -> None:
    assert untrusted(origin, trusted) is expected


def test_outside_every_workspace_is_linked() -> None:
    assert gate(item(), facts("allow", outside_workspace=True)) == (Inclusion.LINKED, Why.OUTSIDE_WORKSPACE)
    assert gate(item(), facts("deny", outside_workspace=True)) == (Inclusion.EXCLUDED, Why.DENIED)


def test_prompt_buffers_and_secret_prompts_are_never_sent() -> None:
    assert gate(item(), facts("allow", prompt_buffer=True)) == (Inclusion.EXCLUDED, Why.PROMPT_BUFFER)
    assert gate(item(), facts("allow", secret_prompt=True)) == (Inclusion.EXCLUDED, Why.SECRET_PROMPT)


@pytest.mark.parametrize(("policy", "body", "expected"), [
    ("prompt", "text", (Inclusion.INCLUDED, Why.MENTIONED)),
    ("prompt", None, (Inclusion.LINKED, Why.MENTIONED)),
    ("deny", "text", (Inclusion.EXCLUDED, Why.DENIED)),
])
def test_what_the_user_mentions_is_sent_unless_denied(policy: Policy, body: str | None,
                                                      expected: tuple[Inclusion, Why]) -> None:
    assert gate(item(body=body, reason=Reason.MENTION), facts(policy, outside_workspace=True)) == expected
