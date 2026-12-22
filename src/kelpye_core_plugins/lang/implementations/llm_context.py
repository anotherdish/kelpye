"""lang's source for the LLM Context (``llmcontext/interfaces``): the
diagnostics shown in the asked-about View's visible lines, warnings and
worse. Messages are what a Provider (a language server) wrote: untrusted."""

from __future__ import annotations

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.agent.interfaces import ASK
from kelpye_core_plugins.lang.interfaces.diagnostics import ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.requests import Severity
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Reason,
    Target,
    TextOrigin,
    place,
    title_of,
    visible_lines,
)

MAX_DIAGNOSTICS = 50


def register(api: PluginApi, shown: ShownDiagnostics) -> None:
    async def diagnostics(request: LLMContextRequest) -> tuple[LLMContextItem, ...] | None:
        view = request.view
        b = view.buffer
        client = api.client_for(view)
        lines = visible_lines(view)
        visible = Range(Position(lines.first - 1, 0), Position(lines.last, 0))
        found = [s for s in shown.current(b) if s.diagnostic.severity <= Severity.WARNING
                 and s.diagnostic.range.start <= visible.end and visible.start <= s.diagnostic.range.end]
        if not found:
            return None
        rows = []
        for s in found[:MAX_DIAGNOSTICS]:
            d = s.diagnostic
            start = d.range.start
            source = f" [{d.source}]" if d.source else ""
            rows.append(f"{start.line + 1}:{start.col + 1} {d.severity.name.lower()}{source} "
                        f"({s.provider.name}): {d.message}")
        return (LLMContextItem(
            reason=Reason.DIAGNOSTICS, priority=Priority.NORMAL,
            title=title_of(f"diagnostics in {place(b, client.workspace if client is not None else None)} lines {lines.first}-{lines.last}"),
            target=Target.of(b, lines), permission=ASK, text_origin=TextOrigin.PROGRAM, body="\n".join(rows)),)

    api.add_provider("diagnostics", LLMContextRequest.answered_by(diagnostics))
