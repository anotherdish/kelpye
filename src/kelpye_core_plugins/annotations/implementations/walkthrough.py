"""Implements ``Walkthroughs`` and ``WalkthroughControl``: each live
Walkthrough is a run of ``WALKTHROUGH`` that provides its control and its
current step as an LLM Context source, owns its outline (through a child
labelled with the Origin) and has its steps placed as that Origin's
annotations. When the run ends, however it ends, its steps
go and ``WalkthroughEnded`` says why.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.activity import ActivityRun
from kelpye.interfaces.runtime.command import ClientContext, CommandContext
from kelpye.interfaces.runtime.events import ActivityEnded, EventRecord, LoadEnded
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.cells import wrap
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.prompt import USER
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.implementations.files import current_of
from kelpye_core_plugins.annotations.implementations.llm_context import Items, walkthrough_step
from kelpye_core_plugins.annotations.implementations.render import follow_ups_for
from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore
from kelpye_core_plugins.annotations.interfaces import OUTLINE, POPUP_ON_CURSOR, WALKTHROUGH
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp
from kelpye_core_plugins.annotations.interfaces.models import Annotation, Walkthrough, WalkthroughDraft
from kelpye_core_plugins.annotations.interfaces.service import (
    Origin,
    Placed,
    Stale,
    WalkthroughControl,
    WalkthroughEnded,
    WalkthroughEndReason,
    Walkthroughs,
    WalkthroughState,
    WalkthroughStepped,
)
from kelpye_core_plugins.llmcontext.interfaces.models import LLMContextRequest

WRAP_CELLS = 38
"""Where outline lines wrap."""
MAX_STEP_TEXT = 60


def place_text(p: Placed, root: PurePosixPath | None) -> str:
    """Where a step is, for the outline: ``path:line``, a Buffer's name, or a directory."""
    r = p.resolution
    line = f":{r.range.start.line + 1}" if r.range is not None else ""
    selector = p.annotation.selector
    path = getattr(selector, "path", None)
    if isinstance(r, Stale) or path is None:
        name = path or getattr(selector, "buffer", None) or getattr(selector, "terminal", None) or "terminal"
        return f"{name}{line}"
    location = r.location
    if location is not None and root is not None and location.path.is_relative_to(root):
        return f"{location.path.relative_to(root)}{line}"
    return f"{path}{line}"


def step_title(a: Annotation) -> str:
    """A step's title: its label, else its body's first line."""
    return a.label or a.body.strip().split("\n", 1)[0][:MAX_STEP_TEXT]


@dataclass(frozen=True, slots=True)
class SavedWalkthrough:
    """The live Walkthrough over a Reload; ``shown``: the Clients whose Layout held its outline."""

    origin: Origin
    walkthrough: WalkthroughDraft
    steps: tuple[str, ...]
    current: int | None
    file: Walkthrough | None
    root: PurePosixPath | None
    shown: tuple[ClientId, ...]


@dataclass(frozen=True, slots=True)
class Outline:
    lines: tuple[str, ...]
    steps: tuple[int | None, ...]  # per line: the step it shows


def outline(state: WalkthroughState, root: PurePosixPath | None) -> Outline:
    """The title, then each step: its number and title, and below them where
    it is; every line wrapped to ``WRAP_CELLS``."""
    lines = [*wrap(state.walkthrough.title, WRAP_CELLS), ""]
    steps: list[int | None] = [None] * len(lines)
    for p in state.steps:
        head = f"{'▶' if p.step == state.current else ' '} {p.step}. "
        indent = " " * len(head)
        stale = f"  (stale: {p.resolution.reason})" if isinstance(p.resolution, Stale) else ""
        rows = [*wrap(head + step_title(p.annotation), WRAP_CELLS, indent),
                *wrap(indent + place_text(p, root) + stale, WRAP_CELLS, indent)]
        lines += rows
        steps += [p.step] * len(rows)
    return Outline(tuple(lines), tuple(steps))


class WalkthroughRun(WalkthroughControl):
    def __init__(self, svc: WalkthroughsService, run: ActivityRun, ui: ChildRegistrar, origin: Origin,
                 walkthrough: WalkthroughDraft, steps: tuple[str, ...], file: Walkthrough | None,
                 root: PurePosixPath | None) -> None:
        self.svc = svc
        self.api = svc.api
        self.store = svc.store
        self.run = run
        self.ui = ui
        self.origin = origin
        self.walkthrough = walkthrough
        self.steps = steps
        self.file = file
        self.root = root
        self.current: int | None = None
        self.drawn = Outline((), ())
        with ui.acting():
            self.outline = self.api.buffers.create("*walkthrough*", type=OUTLINE, read_only=True, listed=False)

    @property
    def id(self) -> str:
        return self.run.info.id

    @property
    def state(self) -> WalkthroughState:
        steps = tuple(p for id in self.steps if (p := self.store.get(id)) is not None)
        return WalkthroughState(self.id, self.walkthrough, self.origin, steps, self.current, self.file)

    # --- outline ------------------------------------------------------------------------

    def draw_outline(self) -> None:
        state = self.state
        drawn = self.drawn = outline(state, self.root)
        b = self.outline
        t = b.text
        with self.ui.acting():
            b.apply([TextEdit(Range(Position(0, 0), Position(t.line_count - 1, len(t.line(t.line_count - 1)))),
                              "\n".join(drawn.lines))])
            faces = {p.step: "walkthrough-current" if p.step == state.current else "annotation-stale"
                     for p in state.steps if p.step == state.current or isinstance(p.resolution, Stale)}
            spans = [Span(Range(Position(n, 0), Position(n, len(line))), faces[step])
                     for n, (line, step) in enumerate(zip(drawn.lines, drawn.steps, strict=True))
                     if step in faces]
            self.ui.decoration_layer(b, "walkthrough").replace(spans, version=b.version)

    def show_outline(self, client: ClientContext, *, focus: bool = True) -> View:
        shown = next((v for v in client.layout.views() if v.buffer is self.outline), None)
        if shown is not None:
            if focus:
                client.layout.focus(shown)
            return shown
        with self.ui.acting():
            return client.layout.open(self.outline, focus=focus)

    def step_at(self, line: int) -> int:
        step = self.drawn.steps[line] if 0 <= line < len(self.drawn.steps) else None
        if step is None:
            raise ValueError("not on a step")
        return step

    # --- stepping -----------------------------------------------------------------------

    async def go(self, client: ClientContext, step: int) -> Placed:
        if not 1 <= step <= len(self.steps):
            raise ValueError(f"no step {step}: this Walkthrough has {len(self.steps)}")
        with self.api.span("annotations.walkthrough.step"):
            id = self.steps[step - 1]
            self.current = step
            self.store.set_current(id)
            self.draw_outline()
            e = self.store.entries[id]
            view = self.store.render.work_view(client)
            r = self.store.current_range(e)
            b = self.api.buffers.get(e.buffer) if e.buffer is not None else None
            if b is not None and r is not None:
                view.show(b)
                before = view.selections
                view.select(SelectionSet.cursor(r.start))
                view.reveal(r.start)
                if not self.api.settings.get(POPUP_ON_CURSOR) or view.selections == before:
                    self.store.render.show(client, view, e)
            else:
                self.store.render.show(client, view, e)
            self.api.emit(WalkthroughStepped(scope=GLOBAL_PATH, walkthrough=self.id, step=step,
                                             title=self.walkthrough.title))
            return self.store.placed_of(e)

    async def ask(self, ctx: CommandContext, question: str) -> None:
        follow_ups = follow_ups_for(self.api)
        if follow_ups is None:
            raise ValueError(NO_ASSISTANT)
        state = self.state
        step = state.steps[state.current - 1] if state.current is not None else None
        client = ctx if ctx.has_client else None
        view = self.store.render.work_view(ctx) if client is not None else ctx.view
        await follow_ups.ask(ctx, FollowUp(self.origin, question, step, state, view=view, client=client,
                                      cause=ctx.invocation))

    def quit(self) -> None:
        self.svc.end(self, WalkthroughEndReason.STOPPED)

    def finished(self, reason: WalkthroughEndReason) -> None:
        """The run ended: remove the steps and say why."""
        self.store.remove_walkthrough(self.id)
        self.api.emit(WalkthroughEnded(scope=GLOBAL_PATH, walkthrough=self.id, reason=reason))


class WalkthroughsService(Walkthroughs):
    def __init__(self, api: PluginApi, store: AnnotationsStore) -> None:
        self.api = api
        self.store = store
        self.runs: dict[str, WalkthroughRun] = {}
        api.subscribe(ActivityEnded, self._ended)

    def live(self) -> WalkthroughRun | None:
        return next(reversed(self.runs.values()), None)

    async def start(self, origin: Origin, walkthrough: WalkthroughDraft, *, client: ClientContext | None,
                    view: View | None, file: Walkthrough | None = None) -> WalkthroughState:
        with self.api.span("annotations.walkthrough.start"):
            live = self.live()
            if live is not None and live.origin.key != origin.key:
                await self._confirm(client, live, origin, walkthrough)
            items = await self.store.resolve(origin, walkthrough.steps, view, partial=file is not None,
                                             replay=file is not None)
            self.store.check_room(origin, len(items), ending=self.runs)
            for old in list(self.runs.values()):
                self.end(old, WalkthroughEndReason.REPLACED)
            run = self.api.begin(WALKTHROUGH)
            self.store.live.add(run.info.id)
            placed = self.store.place(origin, items, walkthrough=run.info.id)
            workspace = current_of(self.api, view)
            w = self._run(run, origin, walkthrough, tuple(p.id for p in placed), file,
                          workspace.root.path if workspace else None)
            w.draw_outline()
            if client is not None:
                w.show_outline(client, focus=False)
                await w.go(client, 1)
            return w.state

    def _run(self, run: ActivityRun, origin: Origin, walkthrough: WalkthroughDraft, steps: tuple[str, ...],
             file: Walkthrough | None, root: PurePosixPath | None) -> WalkthroughRun:
        w = WalkthroughRun(self, run, run.child("ui", label=origin.label), origin, walkthrough, steps, file, root)
        self.runs[w.id] = w
        run.provide(WalkthroughControl, w)
        run.in_scope(w.outline).provide(WalkthroughControl, w)

        async def step(_: LLMContextRequest) -> Items:
            return walkthrough_step(self.api, w.state)

        run.add_provider("walkthrough", LLMContextRequest.answered_by(step))
        return w

    # --- over a Reload ------------------------------------------------------------------

    def saved(self) -> SavedWalkthrough | None:
        w = self.live()
        if w is None:
            return None
        shown = tuple(c.client_id for c in self.api.clients() if any(v.buffer is w.outline for v in c.layout.views()))
        return SavedWalkthrough(w.origin, w.walkthrough, w.steps, w.current, w.file, w.root, shown)

    def restore(self, s: SavedWalkthrough) -> None:
        """Go on with the last load's Walkthrough, in a new run: the last one's ended with its Plugin."""
        run = self.api.begin(WALKTHROUGH)
        self.store.live.add(run.info.id)
        for id in s.steps:
            self.store.entries[id].walkthrough = run.info.id
        w = self._run(run, s.origin, s.walkthrough, s.steps, s.file, s.root)
        w.current = s.current
        self.store.set_current(s.steps[s.current - 1] if s.current is not None else None)
        w.draw_outline()

        def loaded(_: EventRecord[LoadEnded]) -> None:  # by now ``ui.region`` is init.py's
            once.cancel()
            for client in self.api.clients():
                if client.client_id in s.shown and self.runs.get(w.id) is w:
                    w.show_outline(client, focus=False)

        once = self.api.subscribe(LoadEnded, loaded)

    async def _confirm(self, client: ClientContext | None, live: WalkthroughRun, origin: Origin,
                       walkthrough: WalkthroughDraft) -> None:
        if client is None:
            raise ValueError("another Walkthrough is live and no Client can confirm replacing it")
        ok = await client.prompt.confirm(
            f"Replace the Walkthrough {live.walkthrough.title[:40]!r} from {live.origin.label} with "
            f"{walkthrough.title[:40]!r} from {origin.label}?", answerer=USER)
        if not ok:
            raise ValueError("the user kept the live Walkthrough")

    def end(self, w: WalkthroughRun, reason: WalkthroughEndReason) -> None:
        if self.runs.pop(w.id, None) is not None:
            w.run.close()
            w.finished(reason)

    def _ended(self, record: EventRecord[ActivityEnded]) -> None:
        """Ended other than through ``end``: ``activity-stop``."""
        w = self.runs.pop(record.event.run, None)
        if w is not None:
            w.finished(WalkthroughEndReason.STOPPED)
