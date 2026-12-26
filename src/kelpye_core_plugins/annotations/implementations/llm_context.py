"""The annotations Plugin's LLM Context sources (``llmcontext/interfaces``).

- ``annotations``: the shown annotations in the View's visible lines.
- ``walkthrough``: the live Walkthrough's current step, added by each run.

Notes are agent-written text, so each Item names its Origin as ``author``
(only that session gets the text; others get the editor-built title) and its title says only who placed it and where.
"""

from __future__ import annotations

from kelpye.interfaces.runtime.content import Lines
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.annotations.interfaces import AGENT_LIST
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Placed, Resolved, WalkthroughState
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

type Items = tuple[LLMContextItem, ...] | None


def _where(api: PluginApi, p: Placed) -> tuple[Target, Buffer | None, str] | None:
    """Where ``p`` is: its Target, Buffer and ``place:line`` (inside the most
    recently active Client's Current Workspace); None for a note on a
    directory or one gone stale without a Buffer."""
    r = p.resolution
    b = api.buffers.get(r.buffer) if r.buffer is not None else None
    location = r.location if isinstance(r, Resolved) else None
    lines = Lines(r.range.start.line + 1, r.range.end.line + 1) if r.range is not None else None
    if b is not None:
        client = api.active_client()
        target, name = Target.of(b, lines), place(b, client.workspace if client is not None else None)
    elif location is not None:
        target, name = Target(location, lines=lines), str(location.path)
    else:
        return None
    return target, b, name + (f":{lines.first}" if lines is not None else "")


def _note(p: Placed) -> str:
    a = p.annotation
    follow = "".join(f"\n- {q}" for q in a.follow_ups)
    return (f"# {a.label}\n\n" if a.label else "") + a.body + (f"\n\nSuggested follow-ups:{follow}" if follow else "")


def _item(api: PluginApi, p: Placed) -> LLMContextItem | None:
    found = _where(api, p)
    if found is None:
        return None
    target, _, where = found
    return LLMContextItem(
        reason=Reason.ANNOTATIONS, priority=Priority.NORMAL, title=title_of(f"annotation by {p.origin.label} at {where}"),
        target=target, permission=AGENT_LIST, text_origin=TextOrigin.AGENT, body=_note(p), mime="text/markdown",
        author=p.origin.key)


def register(api: PluginApi, store: Annotations) -> None:
    async def annotations(request: LLMContextRequest) -> Items:
        view = request.view
        items: list[LLMContextItem] = []
        lines = visible_lines(view)
        visible = Range(Position(lines.first - 1, 0), Position(lines.last, 0))
        shown = {o.origin.key for o in store.origins() if o.visible}
        for p in store.placed(buffer=view.buffer, within=visible):
            if p.walkthrough is None and p.origin.key in shown and (it := _item(api, p)) is not None:
                items.append(it)
        return tuple(items) or None

    api.add_provider("annotations", LLMContextRequest.answered_by(annotations))


def walkthrough_step(api: PluginApi, state: WalkthroughState) -> Items:
    """The live Walkthrough's current step, for its run's ``walkthrough`` source."""
    if state.current is None:
        return None
    p = state.steps[state.current - 1]
    found = _where(api, p)
    if found is None:
        return None
    target, _, where = found
    w = state.walkthrough
    body = f"Walkthrough: {w.title}\n\nStep {state.current} of {len(state.steps)}\n\n{_note(p)}"
    return (LLMContextItem(
        reason=Reason.WALKTHROUGH, priority=Priority.NORMAL,
        title=title_of(f"walkthrough step {state.current} of {len(state.steps)} by {state.origin.label} at {where}"),
        target=target, permission=AGENT_LIST, text_origin=TextOrigin.AGENT, body=body, mime="text/markdown",
        author=state.origin.key),)
