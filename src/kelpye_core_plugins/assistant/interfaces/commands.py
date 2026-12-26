"""The assistant Plugin's Command declarations."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT


@abstract_command("assistant-new", label="new agent session")
def assistant_new(harness: str = "", resume: bool = False) -> str:
    """Open ``harness`` (an assistant.harnesses name; default: assistant.default_harness, the only one, else
    asks) as a new Agent Session where a Console starts (``console.start``), and show it (ui.region: the right
    dock by default). With ``resume`` it opens its own list of earlier conversations. Only the user can.
    Returns the session's id."""
    ...


@abstract_command("assistant", label="open assistant")
def assistant(session: str = "") -> None:
    """Show the current Agent Session (``session``: that one); with none here, start one."""


@abstract_command("assistant-ask", label="ask assistant")
def assistant_ask(question: str = ASKED) -> None:
    """Put ``question``, and where you are, in the current session's input for you to send; with none here,
    start one with it."""


@abstract_command("assistant-explain-at-point", label="explain at point")
def assistant_explain_at_point() -> None:
    """Ask the current session to explain the selection, else the word at point, in an annotation there; with
    none here, start one with it."""


@abstract_command("assistant-sessions-pick", label="agent sessions")
def assistant_sessions_pick(query: str = "", limit: int = DEFAULT_LIMIT) -> Any:
    """Live Agent Sessions: RET shows one, or the Agent Log of one attached from outside; cc stops, or
    disconnects that one; gl shows the log. "resume from" opens a harness's own list of earlier conversations.

    The sessions picker: see ``findandpick``."""
