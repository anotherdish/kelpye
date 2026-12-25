"""Consoles: Buffers you type into and browse, of a type under ``CONSOLE``.

While a View of one is in ``LIVE_INPUT`` you type; in any other type of the
``INPUT`` family you browse. ``Console`` is what a Console does itself when a
View changes between them, a Service at its Buffer or Buffer Type.

``InputConsole`` is a Console made of a transcript, read-only text its owner
draws (``text``), followed by an input region the user edits with ordinary
Commands: the Python Console, an assistant's Thread.

The Buffer is read-only with the input region as its editable tail
(``Buffer.set_editable_from``), so only its owner changes the transcript,
and those changes aren't undo steps. While you type the cursor stays in the
input; while Views show the Buffer and you type in none, the input is
read-only too. Built only on the public API, for any Plugin.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from kelpye.interfaces.runtime.events import (
    EventRecord,
    SelectionChanged,
    ViewClosed,
    ViewCreated,
    ViewSwitched,
    ViewTypesChanged,
)
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.view import View, ViewId
from kelpye.interfaces.ui.view_type import LIVE_INPUT

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi


def end_of(text: Text) -> Position:
    last = text.line_count - 1
    return Position(last, len(text.line(last)))


class Caret(StrEnum):
    """Where typing resumes: at the cursor, after it, or at the input's end."""

    HERE = "here"
    AFTER = "after"
    END = "end"


class Console(ABC):
    """What a Console does itself when a View of it changes between typing
    and browsing. The caller changes the View Type right after, without
    awaiting in between."""

    @abstractmethod
    def before_browse(self, view: View) -> None: ...

    @abstractmethod
    def before_type(self, view: View, at: Caret) -> None:
        """Raises ValueError if it can't be typed into, such as a terminal
        whose shell has exited."""


class InputConsole(Console):
    """``buffer`` (created read-only by ``api``'s owner) as a Console: its
    current text is the transcript, and the input region starts empty after
    it. Provides itself as the Buffer's ``Console``. ``on_redraw`` runs after
    each transcript change, e.g. to place Embeds by line."""

    def __init__(self, api: PluginApi, buffer: Buffer, *, on_redraw: Callable[[], None] = lambda: None) -> None:
        self.api = api
        self.buffer = buffer
        self.text = str(buffer.text)
        self._on_redraw = on_redraw
        self._locked = False
        buffer.set_editable_from(self.length)
        here = api.in_scope(buffer)
        here.provide(Console, self)
        for shown in (ViewTypesChanged, ViewCreated, ViewSwitched):
            here.subscribe(shown, self._on_shown)
        here.subscribe(ViewClosed, lambda _: self._relock())
        self._left = api.subscribe(ViewSwitched, self._on_left)  # its scope is the Buffer switched to
        here.subscribe(SelectionChanged, lambda r: self._keep_in_input(r.event.view, end=False))

    @property
    def length(self) -> int:
        """Where the input region starts, as an offset into the Buffer."""
        return len(self.text)

    @property
    def open(self) -> bool:
        return self.api.buffers.get(self.buffer.id) is self.buffer

    def views(self) -> list[View]:
        """Every View showing the Buffer, floats included."""
        if not self.open:
            return []
        return [v for c in self.api.clients() for v in (*c.layout.views(), *c.layout.floats())
                if v.buffer.id == self.buffer.id]

    # --- the transcript ---------------------------------------------------------------------

    def replace(self, start: int, end: int, text: str) -> None:
        """Replace transcript offsets ``[start, end)`` with ``text``, keeping
        the input region and the Selections in it. A View scrolled away
        from its cursor stays where it is."""
        if not 0 <= start <= end <= self.length:
            raise ValueError(f"[{start}, {end}) isn't in the transcript")
        if not self.open:
            self.text = self.text[:start] + text + self.text[end:]
            return
        b = self.buffer
        t = b.text
        kept = [(v, self._relative(v, t), _sees_cursor(v)) for v in self.views()]
        self.text = self.text[:start] + text + self.text[end:]
        b.apply([TextEdit(Range(t.position_at(start), t.position_at(end)), text)])
        self.lock(self._locked)
        t = b.text
        for v, rel, seen in kept:
            if rel is not None:
                self._select(v, t, rel[0], rel[1], reveal=seen)
        self._on_redraw()

    def append(self, text: str) -> None:
        self.replace(self.length, self.length, text)

    # --- typing and browsing ----------------------------------------------------------------

    def before_browse(self, view: View) -> None:
        self._relock(leaving=view)

    def before_type(self, view: View, at: Caret) -> None:
        text, head = self.buffer.text, view.selections.main.head
        if at is Caret.END or not self.in_input(view):
            head = end_of(text)
        elif at is Caret.AFTER:
            head = Position(head.line, min(head.col + 1, len(text.line(head.line))))
        self.lock(False)
        view.select(SelectionSet.cursor(head))
        view.reveal(head)

    def _on_shown(self, record: EventRecord[Any]) -> None:
        self._relock()
        self._keep_in_input(record.event.view, end=True)

    def _on_left(self, record: EventRecord[ViewSwitched]) -> None:
        if not self.open:
            self._left.cancel()
        elif record.event.previous == self.buffer.id:
            self._relock()

    def _relock(self, leaving: View | None = None) -> None:
        """Lock the input while Views show it and you type in none of them but ``leaving``."""
        if self.open:
            views = self.views()
            self.lock(bool(views) and not any(LIVE_INPUT in v.types for v in views if v is not leaving))

    def _keep_in_input(self, id: ViewId, *, end: bool) -> None:
        """While typing, bring a cursor that left the input back to its start, or its ``end``."""
        view = self.api.view(id)
        if (view is None or not self.open or view.buffer is not self.buffer or LIVE_INPUT not in view.types
                or self.in_input(view)):
            return
        view.select(SelectionSet.cursor(end_of(self.buffer.text) if end else self.input_start()))

    # --- the input region -------------------------------------------------------------------

    def lock(self, locked: bool) -> None:
        """Whether the input region too is read-only to everyone but the owner."""
        self._locked = locked
        with self.api.as_owner():
            self.buffer.set_editable_from(None if locked else self.length)

    def input_start(self) -> Position:
        return self.buffer.text.position_at(self.length)

    def input_text(self) -> str:
        t = self.buffer.text
        return t.slice(Range(t.position_at(self.length), end_of(t)))

    def in_input(self, view: View) -> bool:
        start = self.input_start()
        return all(s.range.start >= start for s in view.selections.selections)

    def cursor(self, view: View) -> int:
        """The main cursor's offset in the input, or the input's end when
        the cursor is in the transcript."""
        at = self.buffer.text.offset_of(view.selections.main.head) - self.length
        return at if at >= 0 else len(self.input_text())

    def set_input(self, text: str, view: View | None = None, cursor: int | None = None) -> None:
        """Replace the input with ``text``, the cursor of ``view`` (default:
        every View of the Buffer) at ``cursor`` (default: the end)."""
        b = self.buffer
        t = b.text
        b.apply([TextEdit(Range(t.position_at(self.length), end_of(t)), text)])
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
            a, h = t.offset_of(s.anchor) - self.length, t.offset_of(s.head) - self.length
            if min(a, h) < 0:
                return None
            rel.append((a, h))
        return rel, view.selections.primary

    def _select(self, view: View, t: Text, rel: Sequence[tuple[int, int]], primary: int, *,
                reveal: bool = True) -> None:
        sels = [Selection(t.position_at(self.length + a), t.position_at(self.length + h)) for a, h in rel]
        view.select(SelectionSet.of(sels, primary))
        if reveal:
            view.reveal(view.selections.main.head)


def _sees_cursor(view: View) -> bool:
    rows = view.visible_rows()
    return not rows or rows[0].start <= view.selections.main.head <= rows[-1].end


__all__ = ["Caret", "Console", "InputConsole", "end_of"]
