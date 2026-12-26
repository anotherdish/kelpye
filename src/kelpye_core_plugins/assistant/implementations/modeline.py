"""An assistant Buffer's mode line (``ui.mode_line`` at ``ASSISTANT``):
kelpye's part of the title first (Workspace, then the Agent Session's Owner
Label, or "ended"), then the agent's own title, its state and its
mode option, and how full the agent's context is."""

from __future__ import annotations

from kelpye.interfaces.core_settings import ModeLine
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, SessionState, Usage
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.implementations.buffer import Assistant, workspace_name
from kelpye_core_plugins.assistant.interfaces import WAITING

MODE = "mode"
"""The id agents give their mode option (ACP session modes)."""

STATES = {
    SessionState.STARTING: "starting",
    SessionState.IDLE: "idle",
    SessionState.RUNNING: "running",
    SessionState.NEEDS_YOU: "needs you",
    SessionState.ENDED: "ended",
    SessionState.FAILED: "failed",
    SessionState.ATTACHED: "attached",
}


def title(info: AgentSessionInfo) -> str:
    head = f"{workspace_name(info)} · {info.label if info.live is not None else 'ended'}"
    return f"{head} — {info.title}" if info.title else head


def mode(info: AgentSessionInfo) -> str | None:
    option = next((o for o in info.need_conversation().options if o.id == MODE), None)
    if option is None:
        return None
    return next((c.name for c in option.choices if c.value == option.value), str(option.value))


FULL = 0.8
"""The part of the agent's context used from which it is drawn as a warning."""


def _count(n: int) -> str:
    return str(n) if n < 1000 else f"{n / 1000:.1f}k" if n < 10_000 else f"{round(n / 1000)}k"


def usage(u: Usage) -> str:
    """``context 45% of 200k, $0.42``"""
    used = f"{round(100 * u.used / u.size)}% of {_count(u.size)}" if u.size else _count(u.used)
    cost = "" if u.cost is None else f", ${u.cost:.2f}" if u.currency == "USD" else f", {u.cost:.2f} {u.currency}"
    return f"context {used}{cost}"


def mode_line(assistant: Assistant) -> ModeLine:
    def draw(view: View) -> tuple[StyledRun, ...]:
        state = "".join(f" <{t.label}>" for t in view.types if t.label)
        tv = assistant.of(view.buffer)
        if tv is None:
            return (StyledRun(f"{state} {view.buffer.name} "),)
        info = tv.info
        shown = mode(info)
        face = (WAITING,) if info.state is SessionState.NEEDS_YOU else ()
        out = [StyledRun(f"{state} {title(info)}  "), StyledRun(f"[{STATES[info.state]}]", face)]
        if shown is not None:
            out.append(StyledRun(f"  mode: {shown}"))
        if servers := info.need_conversation().mcp_servers:
            out.append(StyledRun(f"  can use: {', '.join(servers)}"))
        if (u := info.need_conversation().usage) is not None:
            out += [StyledRun("  "), StyledRun(usage(u), ("warning",) if u.size and u.used >= FULL * u.size else ())]
        if tv.without:
            out.append(StyledRun(f"  {len(tv.without)} removed from context"))
        return (*out, StyledRun(" "))

    return draw


__all__ = ["MODE", "STATES", "mode", "mode_line", "title", "usage"]
