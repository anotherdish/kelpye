"""The Console (``plugins/repl.py``): the ``*python*`` Buffer, drawn from
``PythonShell.watch``, so it can be rebuilt after a Reload.

The transcript (``entries``) follows the Shell from activation; the Buffer
is made when the Console is first opened, and again if it was closed.

Only the input region can be edited (``ui/transcript.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import dataclass, field
from typing import Any

from kelpye_core_plugins.repl.interfaces import CONSOLE, REPL
from kelpye.interfaces.runtime.agent import AgentPermissionChanged
from kelpye.interfaces.runtime.events import EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.python import KEPT_EVALUATIONS, Evaluation, Status
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.decoration import Decoration, DecorationLayer, EmbedBlock, VirtualText
from kelpye.interfaces.ui.embed import EmbedId, Image
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.transcript import Transcript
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


class Console:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.entries: list[Entry] = []
        self.numbered: dict[int, Entry] = {}
        self.last_number = 0  # the newest Evaluation's number: the input runs as the next
        self.embeds: dict[tuple[int, int], Any] = {}  # (number, output index) -> Embed
        self.labels: dict[str, str] = {}  # session owner -> Owner Label, for notes after it ends
        self.transcript: Transcript | None = None
        self._layer: DecorationLayer | None = None
        self.history_pos = -1  # -1: not recalling; else an index into PythonShell.history()
        self.draft = ""
        self.tasks: set[asyncio.Task[Any]] = set()

    # --- the Buffer -----------------------------------------------------------------------

    @property
    def buffer(self) -> Buffer | None:
        """The Console Buffer, if it is open."""
        t = self.transcript
        return t.buffer if t is not None and t.open else None

    def need(self) -> Transcript:
        t = self.transcript
        if t is None or not t.open:
            raise ValueError("the Console isn't open")
        return t

    def open(self) -> Buffer:
        """The Console Buffer, made and drawn if it isn't open."""
        b = self.buffer
        if b is not None:
            return b
        text = "".join(e.text for e in self.entries)
        b = self.api.buffers.create(CONSOLE, type=REPL, text=text, read_only=True)
        self._layer = self.api.decoration_layer(b, "console")
        self.transcript = Transcript(self.api, b, on_redraw=self._place)
        self._place()
        return b

    def find(self, buffer: Buffer) -> Transcript | None:
        """The Console's Transcript if ``buffer`` is it (``Transcript.middleware``)."""
        t = self.transcript
        return t if t is not None and t.open and t.buffer.id == buffer.id else None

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
        end = start + len(entry.text)
        entry.text, entry.placed, entry.lines = blk.text, placed, blk.text.count("\n")
        self._replace(start, end, entry.text)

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
        """Replace transcript offsets ``[start, end)`` of the Buffer, if it is open."""
        if self.buffer is not None:
            self.need().replace(start, end, text)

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

    def decorate(self, view: View, first: int, last: int) -> list[Decoration]:
        """ViewDecorator: the prompt before each visible input line,
        ``In [n]:`` on the first and ``...:`` on the rest. Drawn, not
        stored, so the input region holds only code."""
        b = self.buffer
        if b is None or view.buffer.id != b.id:
            return []
        t = b.text
        start = self.need().input_start()
        head = render.prompt(self.last_number + 1)
        more = render.continuation(head)
        return [VirtualText(Position(line, start.col if line == start.line else 0),
                            (StyledRun(head if line == start.line else more, (PROMPT,)),))
                for line in range(max(first, start.line), min(last, t.line_count - 1) + 1)]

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
