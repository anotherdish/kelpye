"""The bundled ``assistant`` Plugin's contract: the harnesses the user runs as
Agent Sessions (``runtime/harness.py``), and the Commands that open them and
put questions to them.

A harness is the user's own coding agent CLI in a terminal of kelpye's. It
keeps its conversations, approvals and settings; kelpye keeps nothing of it but
the live Agent Session.

The **current session** of a View is the one it shows; else, among those
started where a new one from that View would start (``ConsoleStart``), one
shown in the same Client, else the newest.

A question goes into the current session's own queue where its adapter can put
it there; else as text in its input, never sent: the user reads it there and
presses Enter. With no session it is the first
question of a new one. The Plugin provides ``FollowUps`` for annotations.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.harness import HARNESS_NAME, Harness

PLUGIN = "assistant"
PROMPT_CONTEXT = "agent-prompt-context"
"""The Agent Tool a harness's adapter attaches to each prompt the user types there;
its ``enabled`` Setting turns that off."""


def _harnesses(value: Any) -> Mapping[str, Harness]:
    if not isinstance(value, Mapping):
        raise ValueError("assistant.harnesses is a table of names to Harness")
    for name, harness in value.items():
        if not isinstance(name, str) or not HARNESS_NAME.fullmatch(name):
            raise ValueError(f"invalid assistant.harnesses name {name!r:.40}: 1-32 of [a-z0-9._-]")
        if not isinstance(harness, Harness):
            raise ValueError(f"assistant.harnesses[{name!r}] must be a Harness, such as ClaudeCode()")
    return MappingProxyType(dict(value))


HARNESSES: Setting[Mapping[str, Harness]] = Setting(
    f"{PLUGIN}.harnesses", Mapping, MappingProxyType({}),
    "The coding agents SPC a n opens: names, which label their sessions agent:<name>#<n>, mapped to ClaudeCode(), "
    "Codex() or Harness(argv) (assistant/interfaces/harnesses.py). One attaches without asking, so only init.py "
    "sets it. Environment values are never shown.",
    read_at="global", user_only=True, validate=_harnesses, merge=True,
)
DEFAULT_HARNESS: Setting[str] = Setting(
    f"{PLUGIN}.default_harness", str, "",
    "The assistant.harnesses name assistant-new and questions start; empty: the only one, else ask.",
    read_at="global")
NOTIFY: Setting[bool] = Setting(
    f"{PLUGIN}.notify", bool, True,
    "Notify when an agent needs you, or finishes while you aren't looking at it. Only linked ones, such as "
    "ClaudeCode(), say so.",
    read_at="global")
SETTINGS = (HARNESSES, DEFAULT_HARNESS, NOTIFY)

__all__ = ["DEFAULT_HARNESS", "HARNESSES", "NOTIFY", "PLUGIN", "PROMPT_CONTEXT", "SETTINGS"]
