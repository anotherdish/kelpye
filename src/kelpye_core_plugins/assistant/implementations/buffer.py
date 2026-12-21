"""Assistant Buffers: one ``ThreadView`` per Thread, drawn from
``AgentThreads.watch``, so a Reload rebuilds them. The transcript follows the
Thread from activation; its Buffer is made when it is first shown, and again
if it was closed.

Each entry is a ``render.Block`` at a place in the transcript; an entry
that changes (a streamed message, a tool call's status) is drawn again in
place, and the entry → lines map answers RET, TAB and provenance. Closing a
Buffer closes its Thread, after asking (``Buffers.guard_close``) while a
turn runs.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import PurePosixPath

from kelpye.interfaces.runtime.agent_threads import Entry, EntryId, ThreadId, ThreadInfo, ThreadState, ThreadUpdate
from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, ViewFocused
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.decoration import Decoration, DecorationLayer, GutterMark, Span, VirtualText
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.transcript import Transcript, end_of
from kelpye.interfaces.ui.view import View, ViewId
from kelpye_core_plugins.assistant.implementations import render
from kelpye_core_plugins.assistant.implementations.explain import Explains
from kelpye_core_plugins.assistant.interfaces import AGENT, ASSISTANT, PROMPT, AssistantThreads

log = logging.getLogger(__name__)

BUSY = (ThreadState.RUNNING, ThreadState.NEEDS_YOU)
INPUT_PROMPT = "› "


class ThreadView:
    """One Thread as drawn: its entries in order, their Blocks, and its Buffer while open."""

    def __init__(self, api: PluginApi, info: ThreadInfo) -> None:
        self.api = api
        self.info = info
        self.seq = 0
        self.order: list[EntryId] = []
        self.entries: dict[EntryId, Entry] = {}
        self.blocks: dict[EntryId, render.Block] = {}
        self.labels: dict[EntryId, str] = {}  # the Owner Label an entry was first drawn with
        self.unfolded: set[EntryId] = set()
        self.status = render.status(info.state)
        self.transcript: Transcript | None = None
        self.layer: DecorationLayer | None = None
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
        self.seq = update.seq
        self.info = update.info
        for e in update.entries:
            self.entries[e.id] = e
            if e.id not in self.blocks:
                self.order.append(e.id)
                self.labels[e.id] = self.label
            self._draw(e.id)
        status = render.status(self.info.state)
        if status != self.status:
            start = self._offset(len(self.order))
            old, self.status = self.status, status
            self._replace(start, start + len(old.text), status.text)
        self.decorate()

    def _draw(self, id: EntryId) -> None:
        block = render.entry(self.entries[id], self.labels[id], folded=id not in self.unfolded)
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
        self.asked_from: dict[ClientId, ViewId] = {}  # each Client's last focused View outside an assistant Buffer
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
            if tv is not None and tv.buffer is not None:
                self.api.buffers.close(tv.buffer)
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

    def transcript_of(self, buffer: Buffer) -> Transcript | None:
        tv = self.of(buffer)
        return tv.transcript if tv is not None else None

    # --- AssistantThreads -----------------------------------------------------------------

    def current(self, view: View) -> ThreadId | None:
        tv = self.of(view.buffer)
        if tv is not None:
            return tv.id
        b = view.buffer
        root = b.containing_workspace.root if b.containing_workspace is not None else b.directory
        return next((i.id for i in self.api.agent_threads.threads() if i.cwd == root), None)

    def buffer_of(self, thread: ThreadId) -> Buffer | None:
        tv = self.views.get(thread)
        return tv.buffer if tv is not None else None

    # --- Views ----------------------------------------------------------------------------

    def asking_view(self, view: View) -> View:
        """The View a question from ``view`` is about: ``view``, or, from an
        assistant Buffer, the last View focused outside one on its Client."""
        if not view.buffer.type.is_a(ASSISTANT):
            return view
        client = self.api.client_for(view)
        last = self.asked_from.get(client.client_id) if client is not None else None
        found = self.api.view(last) if last is not None else None
        return found if found is not None and not found.buffer.type.is_a(ASSISTANT) else view

    def on_focused(self, record: EventRecord[ViewFocused]) -> None:
        view = self.api.view(record.event.view)
        client = self.api.client_for(view) if view is not None else None
        if view is not None and client is not None and not view.prompt and not view.buffer.type.is_a(ASSISTANT):
            self.asked_from[client.client_id] = view.id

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
        """ViewDecorator: the input region's prompt."""
        tv = self.of(view.buffer)
        t = tv.transcript if tv is not None else None
        if t is None:
            return []
        start = t.input_start()
        if not first <= start.line <= last:
            return []
        return [VirtualText(start, (StyledRun(INPUT_PROMPT, (PROMPT,)),))]

    def decorations(self, view: View) -> Sequence[Decoration]:
        """What ``view``'s assistant Buffer is decorated with (for tests and tools)."""
        tv = self.of(view.buffer)
        if tv is None or tv.layer is None:
            return []
        return tv.layer.query(Range(Position(0, 0), end_of(view.buffer.text)))


def workspace_name(info: ThreadInfo) -> str:
    return PurePosixPath(info.cwd.path).name or "/"


__all__ = ["BUSY", "Assistant", "ThreadView", "free_name", "workspace_name"]
