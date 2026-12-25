"""The annotations Plugin's LLM Context sources (``llmcontext/interfaces``).

- ``annotations``: the shown annotations in the View's visible lines; for a
  question about one (``AnnotationAbout``), its anchored text and the note.
- ``walkthrough``: the live Walkthrough's current step, added by each run.

Notes are agent-written text, so each Item names its Origin as ``author``
(only that session gets the text; others get the editor-built title) and its title says only who placed it and where.
"""

from __future__ import annotations

from kelpye.interfaces.runtime.content import Lines
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.agent.interfaces import READ_BUFFER
from kelpye_core_plugins.annotations.interfaces import AGENT_LIST
from kelpye_core_plugins.annotations.interfaces.follow_ups import AnnotationAbout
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


def _item(api: PluginApi, p: Placed, reason: Reason, priority: Priority) -> LLMContextItem | None:
    found = _where(api, p)
    if found is None:
        return None
    target, _, where = found
    return LLMContextItem(
        reason=reason, priority=priority, title=title_of(f"annotation by {p.origin.label} at {where}"),
        target=target, permission=AGENT_LIST, text_origin=TextOrigin.AGENT, body=_note(p), mime="text/markdown",
        author=p.origin.key)


def register(api: PluginApi, store: Annotations) -> None:
    async def annotations(request: LLMContextRequest) -> Items:
        view = request.view
        about = request.about.id if isinstance(request.about, AnnotationAbout) else None
        items: list[LLMContextItem] = []
        if about is not None and (p := store.get(about)) is not None:
            items += _about(api, p)
        lines = visible_lines(view)
        visible = Range(Position(lines.first - 1, 0), Position(lines.last, 0))
        shown = {o.origin.key for o in store.origins() if o.visible}
        for p in store.placed(buffer=view.buffer, within=visible):
            if p.walkthrough is None and p.origin.key in shown and p.id != about \
                    and (it := _item(api, p, Reason.ANNOTATIONS, Priority.NORMAL)) is not None:
                items.append(it)
        return tuple(items) or None

    api.add_provider("annotations", LLMContextRequest.answered_by(annotations))


def _about(api: PluginApi, p: Placed) -> list[LLMContextItem]:
    """The anchored text, as the file has it, and the note itself."""
    out: list[LLMContextItem] = []
    found = _where(api, p)
    r = p.resolution.range
    if found is not None and found[1] is not None and r is not None:
        target, b, where = found
        assert b is not None
        out.append(LLMContextItem(
            reason=Reason.ANCHOR, priority=Priority.HIGH, title=title_of(f"annotated text at {where}"),
            target=target, permission=READ_BUFFER,
            text_origin=TextOrigin.FILE if b.location is not None else TextOrigin.PROGRAM, body=b.text.slice(r)))
    note = _item(api, p, Reason.ABOUT, Priority.HIGH)
    return [*out, *([note] if note is not None else [])]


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
