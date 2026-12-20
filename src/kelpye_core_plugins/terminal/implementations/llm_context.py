"""The terminal's LLM Context source (``llmcontext/interfaces``): a ``view``
Provider at ``TERMINAL_TYPE``, so it shadows the generic one (and its
selections) for terminals. It offers the live screen with the Host, the
directory the shell reported and any running job, and the last command the
shell reported with its exit code. All of it is what programs wrote, so
untrusted; titles carry only what kelpye knows."""

from __future__ import annotations

from kelpye.interfaces.hosts.host import HostUnavailable
from kelpye.interfaces.runtime.provider import Handler
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Reason,
    Target,
    TextOrigin,
    title_of,
)
from kelpye_core_plugins.terminal.implementations.terminals import Terminals
from kelpye_core_plugins.terminal.interfaces import AGENT_HISTORY, AGENT_READ_SCREEN

type Items = tuple[LLMContextItem, ...] | None


def source(terms: Terminals) -> Handler[tuple[LLMContextItem, ...]]:
    async def view(request: LLMContextRequest) -> Items:
        b = request.view.buffer
        s = terms.of(b)
        if s is None or s.engine is None:
            return None
        rows = len(s.screen.rows) if s.screen is not None else s.size[1]
        screen = "\n".join(s.engine.text(scrollback=False).split("\n")[-rows:]).rstrip("\n")
        facts = [("host", str(s.host_id)), ("cwd", s.shown_cwd())]
        job: str | None = None
        if s.alive and s.pty is not None:
            try:
                fg = await s.pty.foreground()
            except HostUnavailable:
                fg = None
            if fg is not None and fg.busy:
                job = fg.command or "a job"
        if job is not None:
            facts.append(("running", job))
        elif s.exit_code is not None:
            facts.append(("exited", str(s.exit_code)))
        name = f"terminal {b.name} on {s.host_id}"
        out = [LLMContextItem(
            reason=Reason.ACTIVE_VIEW, priority=Priority.HIGH, title=title_of(f"{name} screen"),
            target=Target(buffer=b.id), permission=AGENT_READ_SCREEN, text_origin=TextOrigin.PROGRAM,
            body=screen, facts=tuple(facts))]
        done = next((r for r in reversed(s.records) if r.exit_code is not None), None)
        if done is not None:
            rec = s.record(done)
            out.append(LLMContextItem(
                reason=Reason.ACTIVE_VIEW, priority=Priority.NORMAL, title=title_of(f"last command in {name}"),
                target=Target(buffer=b.id), permission=AGENT_HISTORY, text_origin=TextOrigin.PROGRAM,
                body=f"$ {rec.command}\nexit {rec.exit_code}", facts=(("cwd", rec.cwd or "?"),)))
        return tuple(out)

    return LLMContextRequest.answered_by(view)
