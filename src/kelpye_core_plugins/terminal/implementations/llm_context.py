"""The terminal's LLM Context source (``llmcontext/interfaces``): a ``view``
Provider at ``TERMINAL``, so it shadows the generic one (and its
selections) for terminals. It offers the live screen with the Host, the
directory the shell reported and any running job, and the last command the
shell reported with its exit code. All of it is what programs wrote, so
untrusted; titles carry only what kelpye knows."""

from __future__ import annotations

from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.runtime.terminal import LiveTerminals
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Reason,
    Target,
    TextOrigin,
    title_of,
)
from kelpye_core_plugins.terminal.implementations.terminals import shown_cwd
from kelpye_core_plugins.terminal.interfaces import AGENT_HISTORY, AGENT_READ_SCREEN

type Items = tuple[LLMContextItem, ...] | None


def source(terminals: LiveTerminals) -> Handler[tuple[LLMContextItem, ...]]:
    async def view(request: LLMContextRequest) -> Items:
        b = request.view.buffer
        t = terminals.get(b)
        if t is None or t.reader is None:
            return None
        screen = "\n".join(t.reader.text(scrollback=False).split("\n")[-t.size[1]:]).rstrip("\n")
        facts = [("host", str(t.start.host)), ("cwd", shown_cwd(t))]
        now = await t.foreground()
        if now.busy:
            facts.append(("running", now.command or "a job"))
        elif t.exit_code is not None:
            facts.append(("exited", str(t.exit_code)))
        name = f"terminal {b.name} on {t.start.host}"
        out = [LLMContextItem(
            reason=Reason.ACTIVE_VIEW, priority=Priority.HIGH, title=title_of(f"{name} screen"),
            target=Target(buffer=b.id), permission=AGENT_READ_SCREEN, text_origin=TextOrigin.PROGRAM,
            body=screen, facts=tuple(facts))]
        rec = next((r for r in reversed(t.records) if r.exit_code is not None), None)
        if rec is not None:
            out.append(LLMContextItem(
                reason=Reason.ACTIVE_VIEW, priority=Priority.NORMAL, title=title_of(f"last command in {name}"),
                target=Target(buffer=b.id), permission=AGENT_HISTORY, text_origin=TextOrigin.PROGRAM,
                body=f"$ {rec.command}\nexit {rec.exit_code}", facts=(("cwd", rec.cwd or "?"),)))
        return tuple(out)

    return LLMContextRequest.answered_by(view)
