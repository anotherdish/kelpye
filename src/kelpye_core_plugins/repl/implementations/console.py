"""The Console (``plugins/repl.py``): the ``*python*`` Buffer, drawn from
``PythonShell.watch``, so it can be rebuilt after a Reload.

The transcript (``entries``) follows the Shell from activation; the Buffer
is made when the Console is first opened, and again if it was closed.

Only the input region can be edited. The Buffer is read-only, so only
``repl`` changes it, and ``guard`` (Command Middleware) unlocks it for a
Command run that targets a Console View whose Selections are all in the
input region. If such a run reaches into the transcript anyway (a
backspace at the region's start, say), the Buffer is put back as it was.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, field
from typing import Any

from kelpye_core_plugins.repl.interfaces import CONSOLE, REPL
from kelpye.interfaces.runtime.agent import AgentPermissionChanged
from kelpye.interfaces.runtime.command import Invocation, Next
from kelpye.interfaces.runtime.events import EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.python import KEPT_EVALUATIONS, Evaluation, Status
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.decoration import Decoration, DecorationLayer, EmbedBlock, VirtualText
from kelpye.interfaces.ui.embed import EmbedId, Image
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import View

from kelpye_core_plugins.repl.implementations import render
from kelpye_core_plugins.repl.implementations.settings import PROMPT

PYTHON_PERMISSIONS = "agent-python-"

IMAGE_ROWS = 12
PAGE_ROWS = 16


@dataclass(eq=False)
class Entry:
    """One Evaluation's block (``number`` set) or a note."""

    number: int | None
    text: str
    status: Status | None = None
    placed: tuple[tuple[int, EmbedId, int], ...] = ()  # (line in the block, Embed, rows)
    lines: int = field(init=False)

    def __post_init__(self) -> None:
        self.lines = self.text.count("\n")


def end_of(text: Text) -> Position:
    last = text.line_count - 1
    return Position(last, len(text.line(last)))


class Console:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.entries: list[Entry] = []
        self.numbered: dict[int, Entry] = {}
        self.last_number = 0  # the newest Evaluation's number: the input runs as the next
        self.embeds: dict[tuple[int, int], Any] = {}  # (number, output index) -> Embed
        self.labels: dict[str, str] = {}  # session owner -> Owner Label, for notes after it ends
        self._buffer: Buffer | None = None
        self._layer: DecorationLayer | None = None
        self.transcript_len = 0  # the input region starts at this offset of the Buffer
        self.redraws = 0
        self.unlocked = 0
        self.history_pos = -1  # -1: not recalling; else an index into PythonShell.history()
        self.draft = ""
        self.tasks: set[asyncio.Task[Any]] = set()

    # --- the Buffer -----------------------------------------------------------------------

    @property
    def buffer(self) -> Buffer | None:
        """The Console Buffer, if it is open."""
        b = self._buffer
        return b if b is not None and self.api.buffers.get(b.id) is b else None

    def need_buffer(self) -> Buffer:
        b = self.buffer
        if b is None:
            raise ValueError("the Console isn't open")
        return b

    def open(self) -> Buffer:
        """The Console Buffer, made and drawn if it isn't open."""
        b = self.buffer
        if b is not None:
            return b
        text = "".join(e.text for e in self.entries)
        b = self._buffer = self.api.buffers.create(CONSOLE, type=REPL, text=text, read_only=True)
        self.transcript_len = len(text)
        self._layer = self.api.decoration_layer(b, "console")
        self._place()
        return b

    def views(self) -> list[View]:
        b = self.buffer
        if b is None:
            return []
        return [v for c in self.api.clients() for v in (*c.layout.views(), *c.layout.floats())
                if v.buffer.id == b.id]

    # --- the transcript -------------------------------------------------------------------

    async def follow(self) -> None:
        async for ev in self.api.python.watch():
            self.show(ev)

    def show(self, ev: Evaluation) -> None:
        self.last_number = max(self.last_number, ev.number)
        blk = render.block(ev)
        placed = self._embed(ev.number, blk)
        entry = self.numbered.get(ev.number)
        if entry is None:
            entry = Entry(ev.number, blk.text, ev.status, placed)
            self.numbered[ev.number] = entry
            self._append(entry)
            return
        entry.status = ev.status
        if (entry.text, entry.placed) == (blk.text, placed):
            return
        i = self.entries.index(entry)
        start = sum(len(e.text) for e in self.entries[:i])
        end = start + sum(len(e.text) for e in self.entries[i:])
        entry.text, entry.placed, entry.lines = blk.text, placed, blk.text.count("\n")
        self._replace(start, end, "".join(e.text for e in self.entries[i:]))

    def note(self, text: str) -> None:
        self._append(Entry(None, render.note(text).text))

    def on_permission(self, record: EventRecord[AgentPermissionChanged]) -> None:
        """A note for each answer, grant or revoke of an ``agent-python-*`` Permission."""
        ev = record.event
        for s in self.api.agent_sessions():
            self.labels[s.owner] = s.label
        if not ev.permission.startswith(PYTHON_PERMISSIONS):
            return
        label = self.labels.get(ev.session, ev.session)
        what = {"no": "refused by the user", "once": "allowed once by the user",
                "session": "allowed for the session", "revoked": "revoked"}[ev.change]
        self.note(f"{label}: {ev.permission} {what}")

    def _embed(self, number: int, blk: render.Block) -> tuple[tuple[int, EmbedId, int], ...]:
        placed: list[tuple[int, EmbedId, int]] = []
        for r in blk.rich:
            key = (number, r.output)
            embed = self.embeds.get(key)
            if embed is None:
                content = r.content
                try:
                    embed = self.api.embed(content) if isinstance(content, Image) else self.api.embed(content)
                except ValueError:  # undecodable, or over the owner's Embed budget: text only
                    continue
                self.embeds[key] = embed
            placed.append((r.line, embed.id, IMAGE_ROWS if isinstance(r.content, Image) else PAGE_ROWS))
        return tuple(placed)

    def _append(self, entry: Entry) -> None:
        end = sum(len(e.text) for e in self.entries)
        self.entries.append(entry)
        self._replace(end, end, entry.text)
        if len(self.entries) > KEPT_EVALUATIONS:
            drop = self.entries[: len(self.entries) - KEPT_EVALUATIONS]
            del self.entries[: len(drop)]
            for e in drop:
                if e.number is not None:
                    self.numbered.pop(e.number, None)
                    for key in [k for k in self.embeds if k[0] == e.number]:
                        self.embeds.pop(key).close()
            self._replace(0, sum(len(e.text) for e in drop), "")

    def _replace(self, start: int, end: int, text: str) -> None:
        """Replace transcript offsets ``[start, end)`` of the Buffer, if it
        is open, keeping the input region and the Selections in it."""
        b = self.buffer
        if b is None:
            return
        t = b.text
        kept = [(v, self._relative(v, t)) for v in self.views()]
        b.apply([TextEdit(Range(t.position_at(start), t.position_at(end)), text)])
        self.transcript_len += len(text) - (end - start)
        self.redraws += 1
        t = b.text
        for v, rel in kept:
            if rel is not None:
                self._select(v, t, rel[0], rel[1])
        self._place()

    def _place(self) -> None:
        b, layer = self.buffer, self._layer
        if b is None or layer is None:
            return
        blocks: list[EmbedBlock] = []
        line = 0
        for e in self.entries:
            blocks.extend(EmbedBlock(line + at, embed, rows) for at, embed, rows in e.placed)
            line += e.lines
        layer.replace(blocks, version=b.version)

    # --- the input region -----------------------------------------------------------------

    def input_start(self) -> Position:
        return self.need_buffer().text.position_at(self.transcript_len)

    def input_text(self) -> str:
        t = self.need_buffer().text
        return t.slice(Range(t.position_at(self.transcript_len), end_of(t)))

    def decorate(self, view: View, first: int, last: int) -> list[Decoration]:
        """ViewDecorator: the prompt before each visible input line,
        ``In [n]:`` on the first and ``...:`` on the rest. Drawn, not
        stored, so the input region holds only code."""
        b = self.buffer
        if b is None or view.buffer.id != b.id:
            return []
        t = b.text
        start = t.position_at(self.transcript_len)
        head = render.prompt(self.last_number + 1)
        more = render.continuation(head)
        return [VirtualText(Position(line, start.col if line == start.line else 0),
                            (StyledRun(head if line == start.line else more, (PROMPT,)),))
                for line in range(max(first, start.line), min(last, t.line_count - 1) + 1)]

    def in_input(self, view: View) -> bool:
        start = self.input_start()
        return all(s.range.start >= start for s in view.selections.selections)

    def cursor(self, view: View) -> int:
        """The main cursor's offset in the input, or the input's end when
        the cursor is in the transcript."""
        at = self.need_buffer().text.offset_of(view.selections.main.head) - self.transcript_len
        return at if at >= 0 else len(self.input_text())

    def set_input(self, text: str, view: View | None = None, cursor: int | None = None) -> None:
        """Replace the input with ``text``, the cursor of ``view`` (default:
        every Console View) at ``cursor`` (default: the end)."""
        b = self.need_buffer()
        t = b.text
        b.apply([TextEdit(Range(t.position_at(self.transcript_len), end_of(t)), text)])
        at = len(text) if cursor is None else cursor
        t = b.text
        for v in [view] if view is not None else self.views():
            self._select(v, t, [(at, at)], 0)

    def insert(self, view: View, text: str) -> None:
        """Insert at ``view``'s main cursor, or at the end if it isn't in the input."""
        code, at = self.input_text(), self.cursor(view)
        self.set_input(code[:at] + text + code[at:], view, at + len(text))

    def _relative(self, view: View, t: Text) -> tuple[list[tuple[int, int]], int] | None:
        """``view``'s Selections as offsets into the input, if all are in it."""
        rel: list[tuple[int, int]] = []
        for s in view.selections.selections:
            a, h = t.offset_of(s.anchor) - self.transcript_len, t.offset_of(s.head) - self.transcript_len
            if min(a, h) < 0:
                return None
            rel.append((a, h))
        return rel, view.selections.primary

    def _select(self, view: View, t: Text, rel: Sequence[tuple[int, int]], primary: int) -> None:
        sels = [Selection(t.position_at(self.transcript_len + a), t.position_at(self.transcript_len + h))
                for a, h in rel]
        view.select(SelectionSet.of(sels, primary))
        view.reveal(view.selections.main.head)

    async def guard(self, inv: Invocation, call_next: Next) -> Any:
        """Command Middleware: let a run edit the input region (see the module docstring)."""
        ctx = inv.ctx
        b = self.buffer
        if b is None or not ctx.has_client or ctx.view.buffer.id != b.id or not self.in_input(ctx.view):
            return await call_next(inv)
        before, version, redraws, start = self.input_text(), b.version, self.redraws, self.input_start()
        self.unlocked += 1
        b.set_read_only(False)
        try:
            return await call_next(inv)
        finally:
            self.unlocked -= 1
            if self.buffer is b:
                if not self.unlocked:
                    b.set_read_only(True)
                if not self._intact(b, version, redraws, start):
                    self._restore(b, before)

    def _intact(self, b: Buffer, version: int, redraws: int, start: Position) -> bool:
        """Whether the transcript is as drawn, after a run that may have edited."""
        if self.redraws == redraws:
            batches = b.edits_since(version)
            if batches is not None:
                return all(e.range.start >= start for batch in batches for e in batch)
        t = b.text
        try:
            drawn = t.slice(Range(Position(0, 0), t.position_at(self.transcript_len)))
        except ValueError:
            return False
        return drawn == "".join(e.text for e in self.entries)

    def _restore(self, b: Buffer, code: str) -> None:
        t = b.text
        b.apply([TextEdit(Range(Position(0, 0), end_of(t)), "".join(e.text for e in self.entries) + code)])
        self.redraws += 1
        t = b.text
        for v in self.views():
            self._select(v, t, [(len(code), len(code))], 0)
        self._place()

    # --- Evaluations the Console starts ---------------------------------------------------

    async def launch(self, coro: Coroutine[Any, Any, Evaluation]) -> None:
        """Queue an Evaluation without waiting for it to finish, raising
        what ``evaluate`` refuses with (PermissionError for an Agent
        Session, say), so the run that asked fails.

        A plain task rather than ``spawn_task``: the Evaluation is the
        Shell's and outlives a Reload of ``repl``, which would cancel a task
        ``repl`` owns, and with it the Evaluation (a cell that runs
        ``reload-config``, say)."""
        task = asyncio.ensure_future(coro)
        self.tasks.add(task)
        task.add_done_callback(self._launched)
        await asyncio.sleep(0)  # evaluate checks the caller before it first awaits
        if task.done() and not task.cancelled():
            refused = task.exception()
            if refused is not None:
                raise refused

    def _launched(self, task: asyncio.Task[Any]) -> None:
        self.tasks.discard(task)
        if not task.cancelled():
            task.exception()  # retrieved: launch raised it; evaluate raises nothing later

    def unfinished(self) -> list[Entry]:
        return [e for e in self.entries if e.status in ("queued", "running")]
