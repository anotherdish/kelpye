"""Assistant Buffers: one ``ThreadView`` per Thread, drawn from
``AgentThreads.watch``, so a Reload rebuilds them. The transcript follows the
Thread from activation; its Buffer is made when it is first shown, and again
if it was closed.

Each entry is a ``render.Block`` at a place in the transcript; an entry
that changes (a streamed message, a tool call's status) is drawn again in
place, and the entry → lines map answers RET, TAB and provenance. Only the
current branch is drawn: going to another replaces the lines past where they
part. Closing a
Buffer closes its Thread, after asking (``Buffers.guard_close``) while a
turn runs.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Sequence
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    Entry,
    EntryId,
    Prompt,
    ThreadId,
    ThreadInfo,
    ThreadState,
    ThreadUpdate,
    Turn,
    TurnId,
    UserMessage,
    on_path,
    path_to,
)
from kelpye.interfaces.runtime.events import BufferClosed, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.decoration import Decoration, DecorationLayer, GutterMark, Span, VirtualText
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.transcript import Transcript, end_of
from kelpye.interfaces.ui.view import View, ViewId
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.assistant.implementations import render
from kelpye_core_plugins.assistant.implementations.branches import Branches, Row, rows
from kelpye_core_plugins.assistant.implementations.explain import Explains
from kelpye_core_plugins.assistant.implementations.tokens import tokens
from kelpye_core_plugins.assistant.interfaces import AGENT, ASSISTANT, MENTION, PROMPT, AssistantThreads
from kelpye_core_plugins.llmcontext.interfaces.models import Entry as LLMContextEntry
from kelpye_core_plugins.llmcontext.interfaces.models import ItemRef

log = logging.getLogger(__name__)

BUSY = (ThreadState.RUNNING, ThreadState.NEEDS_YOU)
INPUT_PROMPT = "› "
RECOGNISE_SECONDS = 0.15
"""After typing stops, how long until the draft's mentions are looked up."""


class ThreadView:
    """One Thread as drawn: the entries of its current branch in order, their Blocks, and its Buffer while open."""

    def __init__(self, api: PluginApi, info: ThreadInfo) -> None:
        self.api = api
        self.info = info
        self.seq = 0
        self.turns: dict[TurnId, Turn] = {}
        self.branches: Branches | None = None
        self.order: list[EntryId] = []
        self.entries: dict[EntryId, Entry] = {}
        self.blocks: dict[EntryId, render.Block] = {}
        self.labels: dict[EntryId, str] = {}  # the Owner Label an entry was first drawn with
        self.unfolded: set[EntryId] = set()
        self.status = render.status(info)
        self.transcript: Transcript | None = None
        self.layer: DecorationLayer | None = None
        self.recalled = 0  # which earlier message the input holds, counted from the last; 0: your draft
        self.draft = ""
        self.paths: dict[str, Location] = {}  # mentioned in the draft, as first resolved
        self.lookup: asyncio.TimerHandle | None = None
        self.looked_up = ""  # the draft ``paths`` was last completed for
        self.without: set[ItemRef] = set()  # what the draft is sent without
        self.name: str | None = None  # kept while the Thread is shown, so a resume keeps it

    @property
    def id(self) -> ThreadId:
        return self.info.id

    @property
    def label(self) -> str:
        return self.info.label or f"agent:{self.info.server}"

    @property
    def buffer(self) -> Buffer | None:
        t = self.transcript
        return t.buffer if t is not None and t.open else None

    # --- the model --------------------------------------------------------------------------

    def apply(self, update: ThreadUpdate) -> None:
        if update.seq and update.seq < self.seq:
            return
        moved = update.info.head != self.info.head
        self.seq = update.seq
        self.info = update.info
        self.turns.update((t.id, t) for t in update.turns)
        for e in update.entries:
            moved = moved or e.id not in self.entries
            self.entries[e.id] = e
            self.labels.setdefault(e.id, self.label)
        if moved:
            self._lay_out()
        for e in update.entries:
            if e.id in self.blocks:
                self._draw(e.id)
        if self.branches is not None:
            self.branches.redraw()
        status = render.status(self.info, went_back=any(t.parent == self.info.head for t in self.turns.values()))
        if status != self.status:
            start = self._offset(len(self.order))
            old, self.status = self.status, status
            self._replace(start, start + len(old.text), status.text)
        self.decorate()

    def _block(self, id: EntryId) -> render.Block:
        return render.entry(self.entries[id], self.labels[id], folded=id not in self.unfolded)

    def _lay_out(self) -> None:
        """Draw the entries of the current branch from where they differ from those drawn."""
        path = set(path_to(self.turns, self.info.head))
        order = [id for id, e in self.entries.items() if on_path(e, path)]
        same = next((n for n, (a, b) in enumerate(zip(self.order, order, strict=False)) if a != b),
                    min(len(self.order), len(order)))
        start, end = self._offset(same), self._offset(len(self.order))
        for id in self.order[same:]:
            del self.blocks[id]
        self.order = order
        self.blocks.update((id, self._block(id)) for id in order[same:])
        text = "".join(self.blocks[id].text for id in order[same:])
        if text or end > start:
            self._replace(start, end, text)

    def _draw(self, id: EntryId) -> None:
        block = self._block(id)
        old = self.blocks.get(id)
        if old == block:
            return
        self.blocks[id] = block
        start = self._offset(self.order.index(id))
        self._replace(start, start + (len(old.text) if old is not None else 0), block.text)

    def toggle(self, id: EntryId) -> None:
        self.unfolded ^= {id}
        self._draw(id)
        self.decorate()

    def text(self) -> str:
        return "".join(self.blocks[i].text for i in self.order) + self.status.text

    def _offset(self, index: int) -> int:
        return sum(len(self.blocks[i].text) for i in self.order[:index])

    def _replace(self, start: int, end: int, text: str) -> None:
        t = self.transcript
        if t is not None and t.open:
            t.replace(start, end, text)

    def at_line(self, line: int) -> tuple[EntryId | None, render.Block, int] | None:
        """The entry drawn on transcript ``line`` (None: the status line),
        its Block and the line within it; None past the transcript."""
        top = 0
        for i in self.order:
            block = self.blocks[i]
            if line < top + block.lines:
                return i, block, line - top
            top += block.lines
        if line < top + self.status.lines:
            return None, self.status, line - top
        return None

    # --- the tree -----------------------------------------------------------------------------

    def open_branches(self) -> Branches:
        if self.branches is None or not self.branches.open:
            self.branches = Branches(self.api, f"*assistant-branches:{self.id}*", self._rows)
        return self.branches

    def _rows(self, unfolded: Collection[TurnId]) -> list[Row]:
        threads = self.api.agent_threads
        return rows(self.turns, self.entries.values(), self.info.head, self.info.files_at, lambda turn: threads.can_go(self.id, turn),
                    unfolded, self.label)

    # --- the Buffer ---------------------------------------------------------------------------

    def open(self) -> Buffer:
        b = self.buffer
        if b is not None:
            return b
        taken = {x.name for x in self.api.buffers.all(unlisted=True)}
        if self.name is None or self.name in taken:
            self.name = free_name(self.info.server, taken)
        with self.api.span("assistant.build", entries=len(self.order)):
            b = self.api.buffers.create(self.name, type=ASSISTANT, text=self.text(), read_only=True,
                                        directory=self.info.cwd)
            self.layer = self.api.decoration_layer(b, "assistant")
            self.transcript = Transcript(self.api, b)
            self.api.buffers.guard_close(b, self.close_reason)
            self.decorate()
        return b

    def open_transcript(self) -> Transcript:
        self.open()
        assert self.transcript is not None
        return self.transcript

    def relock(self) -> None:
        """Lock the input while Views show it and you type in none of them."""
        t = self.transcript
        if t is not None and t.open:
            views = t.views()
            t.lock(bool(views) and all(LIVE_INPUT not in v.types for v in views))

    def recall(self, view: View, delta: int) -> None:
        """Replace the input with the message ``-delta`` before the one it
        holds. Going back from an empty draft first takes the queue's last message out of it."""
        t = self.transcript
        assert t is not None
        if delta < 0 and self.recalled == 0 and self.info.queue and not t.input_text():
            prompt = self.api.agent_threads.unqueue(self.id, self.info.queue[-1].id)
            if prompt is not None:
                self._know(prompt)
                t.set_input(prompt.text, view)
            return
        sent = [b for i in self.order if isinstance(b := self.entries[i].body, UserMessage)]
        back = max(0, min(len(sent), self.recalled - delta))
        if back == self.recalled:
            return
        if self.recalled == 0:
            self.draft = t.input_text()
        self.recalled = back
        if back:
            self._know(sent[-back])
        t.set_input(sent[-back].text if back else self.draft, view)

    def edit(self, message: UserMessage) -> None:
        """Put ``message`` back in the input, unless a draft is there."""
        t = self.open_transcript()
        if not t.input_text().strip():
            self.recalled = 0
            self._know(message)
            t.set_input(message.text)

    def _know(self, message: UserMessage | Prompt) -> None:
        """Keep the files ``message`` mentions as it resolved them."""
        at = {(m.start, m.end): m.location for m in message.mentions}
        self.paths.update((r.path, at[r.start, r.end]) for readings in tokens(message.text) for r in readings
                          if (r.start, r.end) in at)

    def sent(self) -> None:
        """The draft was sent."""
        self.recalled = 0
        self.paths.clear()
        self.without.clear()
        self.looked_up = ""

    async def close_reason(self, buffer: Buffer) -> str | None:
        return f"{self.label} is running a turn" if self.info.state in BUSY else None

    def decorations(self) -> list[Decoration]:
        out: list[Decoration] = []
        top = 0
        for i in self.order:
            block = self.blocks[i]
            out.extend(_decorations(block, top))
            top += block.lines
        out.extend(_decorations(self.status, top))
        return out

    def decorate(self) -> None:
        b, layer = self.buffer, self.layer
        if b is not None and layer is not None:
            layer.replace(self.decorations(), version=b.version)


def _decorations(block: render.Block, top: int) -> list[Decoration]:
    out: list[Decoration] = []
    if block.header:
        out.append(VirtualText(Position(top, 0), block.header))
    out.extend(GutterMark(top + line, StyledRun(render.GUTTER, (AGENT,))) for line in block.agent)
    out.extend(Span(Range(Position(top + line, a), Position(top + line, b)), face) for line, a, b, face in block.spans)
    return out


def free_name(server: str, taken: set[str]) -> str:
    """``*assistant:<server>*``, else ``*assistant:<server><n>*`` for the lowest free n."""
    n = 1
    while (name := f"*assistant:{server}*" if n == 1 else f"*assistant:{server}<{n}>*") in taken:
        n += 1
    return name


class Assistant(AssistantThreads):
    """Every Thread's ThreadView, the explains awaiting their turns, and the ``AssistantThreads`` Service."""

    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.views: dict[ThreadId, ThreadView] = {}
        self.explains = Explains(api)

    async def follow(self) -> None:
        async for update in self.api.agent_threads.watch():
            with self.api.span("assistant.update", entries=len(update.entries)):
                try:
                    self.apply(update)
                except Exception:
                    log.exception("assistant: drawing thread %s failed", update.info.id)

    def apply(self, update: ThreadUpdate) -> None:
        id = update.info.id
        if update.removed:
            tv = self.views.pop(id, None)
            if tv is not None:
                for b in (tv.buffer, tv.branches.buffer if tv.branches is not None and tv.branches.open else None):
                    if b is not None:
                        self.api.buffers.close(b)
            return
        tv = self.views.get(id)
        if tv is None:
            tv = self.views[id] = ThreadView(self.api, update.info)
        tv.apply(update)

    def view(self, id: ThreadId) -> ThreadView:
        """``id``'s ThreadView, brought up to date with ``AgentThreads.get`` if ``watch`` lags behind."""
        got = self.api.agent_threads.get(id)
        if got is None:
            raise ValueError(f"no thread {id!r:.40}")
        tv = self.views.get(id)
        if tv is None:
            tv = self.views[id] = ThreadView(self.api, got.info)
        if got.seq > tv.seq:
            tv.apply(got)
        return tv

    def of(self, buffer: Buffer) -> ThreadView | None:
        return next((tv for tv in self.views.values() if (b := tv.buffer) is not None and b.id == buffer.id), None)

    def branches_at(self, buffer: Buffer) -> tuple[ThreadView, Branches] | None:
        """The Thread whose tree ``buffer`` shows."""
        return next(((tv, tv.branches) for tv in self.views.values()
                     if tv.branches is not None and tv.branches.buffer.id == buffer.id), None)

    # --- AssistantThreads -----------------------------------------------------------------

    async def current(self, view: View) -> ThreadId | None:
        tv = self.of(view.buffer)
        if tv is None and (tree := self.branches_at(view.buffer)) is not None:
            tv = tree[0]
        if tv is not None:
            return tv.id
        root, _ = await self.api.workspaces.working_root(self.api.client_for(view))
        return next((i.id for i in self.api.agent_threads.threads() if i.cwd == root), None)

    def buffer_of(self, thread: ThreadId) -> Buffer | None:
        tv = self.views.get(thread)
        return tv.buffer if tv is not None else None

    async def _drafting(self, view: View) -> ThreadView:
        id = await self.current(view)
        if id is None:
            raise ValueError("no assistant Thread here")
        return self.view(id)

    async def context(self, view: View) -> Sequence[LLMContextEntry]:
        from kelpye_core_plugins.assistant.implementations.asking import preview

        return await preview(self.api, await self._drafting(view), self.asking_view(view))

    async def leave_out(self, view: View, item: ItemRef, out: bool = True) -> None:
        tv = await self._drafting(view)
        (tv.without.add if out else tv.without.discard)(item)

    # --- mentions -------------------------------------------------------------------------

    def on_changed(self, id: BufferId) -> None:
        """Look up the draft's mentions once it rests."""
        tv = next((tv for tv in self.views.values() if (b := tv.buffer) is not None and b.id == id), None)
        if tv is None or tv.transcript is None or tv.transcript.input_text() == tv.looked_up:
            return
        if tv.lookup is not None:
            tv.lookup.cancel()
        tv.lookup = asyncio.get_running_loop().call_later(
            RECOGNISE_SECONDS, lambda: self.api.spawn_task(self._look_up(tv), name="assistant mentions"))

    async def _look_up(self, tv: ThreadView) -> None:
        from kelpye_core_plugins.assistant.implementations.mentions import resolve, root_of

        t = tv.transcript
        if t is None or not t.open:
            return
        draft = tv.looked_up = t.input_text()
        view = next(iter(t.views()), None)
        client = self.api.client_for(view) if view is not None else None
        found = await resolve(self.api, draft, root_of(client, tv.info.cwd), tv.paths)
        if tv.looked_up == draft:
            tv.paths.update((token.path, location) for token, location in found)
            tv.decorate()

    # --- Views ----------------------------------------------------------------------------

    def asking_view(self, view: View) -> View:
        """The View a question from ``view`` is about: ``view``, or, from an
        assistant Buffer, its Client's ``recent_view()`` in MAIN."""
        if not view.buffer.type.is_a(ASSISTANT):
            return view
        client = self.api.client_for(view)
        found = client.layout.recent_view() if client is not None else view
        return found if not found.buffer.type.is_a(ASSISTANT) else view

    def on_state(self, id: ViewId) -> None:
        """A View came to show an assistant Buffer, or changed its View Types."""
        view = self.api.view(id)
        tv = self.of(view.buffer) if view is not None else None
        if view is None or tv is None:
            return
        tv.relock()
        self.keep_in_input(id, end=True)

    def keep_in_input(self, id: ViewId, *, end: bool = False) -> None:
        """While ``LIVE_INPUT``, bring a cursor that left the input back to its start, or its ``end``."""
        view = self.api.view(id)
        tv = self.of(view.buffer) if view is not None and LIVE_INPUT in view.types else None
        t = tv.transcript if tv is not None else None
        if view is None or t is None or t.in_input(view):
            return
        view.select(SelectionSet.cursor(end_of(t.buffer.text) if end else t.input_start()))

    def on_closed(self, record: EventRecord[BufferClosed]) -> None:
        """Closing a Thread's Buffer closes the Thread."""
        tv = next((tv for tv in self.views.values()
                   if tv.transcript is not None and tv.transcript.buffer.id == record.event.buffer), None)
        if tv is None:
            return
        tv.transcript = tv.layer = None
        if tv.info.state not in (ThreadState.ENDED, ThreadState.FAILED):
            self.api.spawn_task(self.api.agent_threads.close(tv.id), name=f"assistant close {tv.id}")

    def decorate(self, view: View, first: int, last: int) -> list[Decoration]:
        """ViewDecorator: the input region's prompt and mentions."""
        tv = self.of(view.buffer)
        t = tv.transcript if tv is not None else None
        if t is None:
            return []
        start = t.input_start()
        out: list[Decoration] = []
        if first <= start.line <= last:
            out.append(VirtualText(start, (StyledRun(INPUT_PROMPT, (PROMPT,)),)))
        if tv is not None and tv.paths:
            text = t.buffer.text
            for readings in tokens(t.input_text()):
                m = next((r for r in readings if r.path in tv.paths), None)
                if m is not None:
                    out.append(Span(Range(text.position_at(t.length + m.start), text.position_at(t.length + m.end)),
                                    MENTION))
        return out

    def decorations(self, view: View) -> Sequence[Decoration]:
        """What ``view``'s assistant Buffer is decorated with (for tests and tools)."""
        tv = self.of(view.buffer)
        if tv is None or tv.layer is None:
            return []
        return tv.layer.query(Range(Position(0, 0), end_of(view.buffer.text)))


def workspace_name(info: ThreadInfo) -> str:
    return PurePosixPath(info.cwd.path).name or "/"


__all__ = ["BUSY", "Assistant", "ThreadView", "free_name", "workspace_name"]
