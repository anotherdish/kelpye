"""A session's Turns as a tree: ``rows`` lays them out, ``Branches`` keeps
the Buffer showing them (``assistant/interfaces``: ``BRANCHES``)."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

from kelpye.interfaces.runtime.agent_sessions import Entry, StopReason, Turn, TurnId, UserMessage, clean_title, path_to
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.console import end_of
from kelpye_core_plugins.assistant.implementations import render
from kelpye_core_plugins.assistant.interfaces import BRANCHES, FOLDED, HERE

MAX_LABEL = 100
MAX_FILES = 20


@dataclass(frozen=True, slots=True)
class Row:
    """One line: ``turn``'s own (None: the start's), or one of its conversation (not ``head``)."""

    text: str
    turn: TurnId | None
    head: bool = True
    here: bool = False  # the conversation stands after it


def said(entries: Collection[Entry]) -> dict[TurnId, UserMessage]:
    """What the user asked in each Turn."""
    out: dict[TurnId, UserMessage] = {}
    for e in entries:
        if e.turn is not None and isinstance(e.body, UserMessage):
            out.setdefault(e.turn, e.body)
    return out


def when(at: float) -> str:
    then = time.localtime(at)
    return time.strftime("%H:%M" if then[:3] == time.localtime()[:3] else "%Y-%m-%d %H:%M", then)


def rows(turns: Mapping[TurnId, Turn], entries: Collection[Entry], head: TurnId | None, files_at: TurnId | None,
         can_go: Callable[[TurnId | None], bool], unfolded: Collection[TurnId], label: str) -> list[Row]:
    """Oldest first. Turns that follow each other stand below each other; where the
    conversation branched, each branch is indented under the Turn it left."""
    children: dict[TurnId | None, list[TurnId]] = defaultdict(list)
    for turn in turns.values():
        children[turn.parent].append(turn.id)
    of: dict[TurnId, list[Entry]] = defaultdict(list)
    for e in entries:
        if e.turn is not None:
            of[e.turn].append(e)
    asked = said(entries)
    path = {None, *path_to(turns, head)}

    def row(id: TurnId | None, indent: str) -> Row:
        notes: list[str] = []
        if id is None:
            title = "start"
        else:
            turn = turns[id]
            title = clean_title(asked[id].text, MAX_LABEL) if id in asked else "(no message)"
            notes.append(when(turn.started))
            if turn.stop not in (None, StopReason.END_TURN):
                notes.append(turn.stop.value)
            if turn.files is not None and turn.files.changed:
                n = len(turn.files.changed)
                notes.append(f"{n} file{'' if n == 1 else 's'}")
        if id == files_at != head:
            notes.append("the files are here")
        if id == head:
            notes.append("you are here")
        elif not can_go(id):
            notes.append("can't continue from here")
        return Row(f"{indent}{'●' if id in path else '○'} {title}{''.join(f' · {n}' for n in notes)}", id, here=id == head)

    out: list[Row] = []
    todo: list[tuple[TurnId | None, str, str]] = [(None, "", "")]  # (Turn, its own indent, that of what follows it)
    while todo:
        id, indent, below = todo.pop()
        out.append(row(id, indent))
        after = children[id]
        if id in unfolded and id is not None:
            bar = below + ("│ " if after else "  ")
            files = turns[id].files
            if files is not None:
                out.extend(Row(f"{bar}  changed {clean_title(p, 1000)}", id, False) for p in files.changed[:MAX_FILES])
                if len(files.changed) > MAX_FILES:
                    out.append(Row(f"{bar}  … and {len(files.changed) - MAX_FILES} more", id, False))
            for e in of[id]:
                drawn = render.entry(e, label, folded=True)
                who = "".join(run.text for run in drawn.header).strip()
                out.extend(Row(f"{bar}  {f'{who}: ' if n == 0 and who else ''}{line}", id, False)
                           for n, line in enumerate(drawn.text.splitlines()))
        if len(after) == 1:
            todo.append((after[0], below, below))
            continue
        for n, child in enumerate(reversed(after)):
            last = n == 0
            todo.append((child, below + ("└─" if last else "├─"), below + ("  " if last else "│ ")))
    return out


class Branches:
    """The Buffer of one session's tree, while open. ``draw`` gives its rows."""

    def __init__(self, api: PluginApi, name: str, draw: Callable[[Collection[TurnId]], list[Row]]) -> None:
        self.api = api
        self._draw = draw
        self.unfolded: set[TurnId] = set()
        self.rows = draw(self.unfolded)
        self.buffer: Buffer = api.buffers.create(name, type=BRANCHES, text=self._text(), read_only=True, listed=False)
        self.layer = api.decoration_layer(self.buffer, "assistant")
        self._decorate()

    @property
    def open(self) -> bool:
        return self.api.buffers.get(self.buffer.id) is self.buffer

    def _text(self) -> str:
        return "\n".join(r.text for r in self.rows)

    def row_of(self, turn: TurnId | None) -> int:
        return next((n for n, r in enumerate(self.rows) if r.turn == turn and r.head), 0)

    def at(self, line: int) -> TurnId | None:
        """The Turn on ``line`` (None: the start). Raises ValueError past the last one."""
        if not 0 <= line < len(self.rows):
            raise ValueError("no turn here")
        return self.rows[line].turn

    def toggle(self, turn: TurnId | None) -> None:
        if turn is not None:
            self.unfolded ^= {turn}
            self.redraw()

    def redraw(self) -> None:
        """Draw it again, each cursor staying on its Turn."""
        if not self.open:
            return
        old, self.rows = self.rows, self._draw(self.unfolded)
        if old == self.rows:
            return
        b = self.buffer
        cursors = [(v, v.selections.main.head) for c in self.api.clients() for v in (*c.layout.views(), *c.layout.floats())
                   if v.buffer.id == b.id]
        b.apply([TextEdit(Range(Position(0, 0), end_of(b.text)), self._text())])
        for v, was in cursors:
            line = self.row_of(old[was.line].turn) if was.line < len(old) else 0
            v.select(SelectionSet.cursor(Position(line, min(was.col, len(self.rows[line].text)))))
        self._decorate()

    def _decorate(self) -> None:
        spans = [Span(Range(Position(n, 0), Position(n, len(r.text))), HERE if r.head else FOLDED)
                 for n, r in enumerate(self.rows) if r.text and (not r.head or r.here)]
        self.layer.replace(spans, version=self.buffer.version)


__all__ = ["Branches", "Row", "rows", "said", "when"]
