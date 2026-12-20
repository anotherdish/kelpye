"""An assistant Buffer's mode line (``ui.mode_line`` at ``ASSISTANT``):
kelpye's part of the title first (Workspace, then the Agent Session's Owner
Label, or "ended"), then the agent's own title, the Thread's state and its
mode option."""

from __future__ import annotations

from kelpye.interfaces.core_settings import ModeLine
from kelpye.interfaces.runtime.agent_threads import ThreadInfo, ThreadState
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.implementations.buffer import Assistant, workspace_name
from kelpye_core_plugins.assistant.interfaces import WAITING

MODE = "mode"
"""The id agents give their mode option (ACP session modes)."""

STATES = {
    ThreadState.STARTING: "starting",
    ThreadState.IDLE: "idle",
    ThreadState.RUNNING: "running",
    ThreadState.NEEDS_YOU: "needs you",
    ThreadState.ENDED: "ended",
    ThreadState.FAILED: "failed",
}


def title(info: ThreadInfo) -> str:
    head = f"{workspace_name(info)} · {info.label or 'ended'}"
    return f"{head} — {info.title}" if info.title else head


def mode(info: ThreadInfo) -> str | None:
    option = next((o for o in info.options if o.id == MODE), None)
    if option is None:
        return None
    return next((c.name for c in option.choices if c.value == option.value), str(option.value))


def mode_line(assistant: Assistant) -> ModeLine:
    def draw(view: View) -> tuple[StyledRun, ...]:
        state = f" <{view.key_state.name}>" if view.key_state else ""
        tv = assistant.of(view.buffer)
        if tv is None:
            return (StyledRun(f"{state} {view.buffer.name} "),)
        info = tv.info
        shown = mode(info)
        face = (WAITING,) if info.state is ThreadState.NEEDS_YOU else ()
        return (StyledRun(f"{state} {title(info)}  "), StyledRun(f"[{STATES[info.state]}]", face),
                StyledRun(f"  mode: {shown} " if shown is not None else " "))

    return draw


__all__ = ["MODE", "STATES", "mode", "mode_line", "title"]
