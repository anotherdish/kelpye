"""A transcript Buffer: read-only text its owner draws (``text``), followed
by an input region the user edits with ordinary Commands, such as the
Python Console or an assistant's Thread.

The Buffer stays read-only, so only its owner changes the transcript, and
those changes aren't undo steps. ``Transcript.middleware`` (Command
Middleware) unlocks it for a Command run that targets one of its Views
whose Selections are all in the input region; if such a run reaches into
the transcript anyway (a backspace at the region's start, say), the Buffer
is put back as it was. Built only on the public API, for any Plugin.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from kelpye.interfaces.runtime.command import Invocation, Middleware, Next
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.view import View

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi


def end_of(text: Text) -> Position:
    last = text.line_count - 1
    return Position(last, len(text.line(last)))


class Transcript:
    """``buffer`` (created read-only by the caller) as a transcript: its
    current text is the transcript, and the input region starts empty
    after it. ``on_redraw`` runs after each transcript change, e.g. to
    place Embeds by line."""

    def __init__(self, api: PluginApi, buffer: Buffer, *, on_redraw: Callable[[], None] = lambda: None) -> None:
        self.api = api
        self.buffer = buffer
        self.text = str(buffer.text)
        self.redraws = 0
        self._on_redraw = on_redraw
        self._unlocked = 0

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
        the input region and the Selections in it."""
        if not 0 <= start <= end <= self.length:
            raise ValueError(f"[{start}, {end}) isn't in the transcript")
        if not self.open:
            self.text = self.text[:start] + text + self.text[end:]
            return
        b = self.buffer
        t = b.text
        kept = [(v, self._relative(v, t)) for v in self.views()]
        self.text = self.text[:start] + text + self.text[end:]
        b.apply([TextEdit(Range(t.position_at(start), t.position_at(end)), text)])
        self.redraws += 1
        t = b.text
        for v, rel in kept:
            if rel is not None:
                self._select(v, t, rel[0], rel[1])
        self._on_redraw()

    def append(self, text: str) -> None:
        self.replace(self.length, self.length, text)

    # --- the input region -------------------------------------------------------------------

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

    def _select(self, view: View, t: Text, rel: Sequence[tuple[int, int]], primary: int) -> None:
        sels = [Selection(t.position_at(self.length + a), t.position_at(self.length + h)) for a, h in rel]
        view.select(SelectionSet.of(sels, primary))
        view.reveal(view.selections.main.head)

    # --- editing the input through Commands -------------------------------------------------

    async def guard(self, inv: Invocation, call_next: Next) -> Any:
        """Run ``inv`` with the Buffer unlocked if it targets one of its
        Views with every Selection in the input region."""
        ctx = inv.ctx
        b = self.buffer
        if not self.open or not ctx.has_client or ctx.view.buffer.id != b.id or not self.in_input(ctx.view):
            return await call_next(inv)
        before, version, redraws, start = self.input_text(), b.version, self.redraws, self.input_start()
        self._unlocked += 1
        b.set_read_only(False)
        try:
            return await call_next(inv)
        finally:
            self._unlocked -= 1
            if self.open:
                if not self._intact(version, redraws, start):
                    self._restore(before)
                if not self._unlocked:
                    b.set_read_only(True)

    @staticmethod
    def middleware(find: Callable[[Buffer], Transcript | None]) -> Middleware:
        """Command Middleware guarding the Transcript ``find`` gives for the
        run's View's Buffer (None: not a transcript)."""

        async def guard(inv: Invocation, call_next: Next) -> Any:
            t = find(inv.ctx.view.buffer) if inv.ctx.has_client else None
            return await (t.guard(inv, call_next) if t is not None else call_next(inv))

        return guard

    def _intact(self, version: int, redraws: int, start: Position) -> bool:
        """Whether the transcript is as drawn, after a run that may have edited."""
        b = self.buffer
        if self.redraws == redraws:
            batches = b.edits_since(version)
            if batches is not None:
                return all(e.range.start >= start for batch in batches for e in batch)
        t = b.text
        try:
            drawn = t.slice(Range(Position(0, 0), t.position_at(self.length)))
        except ValueError:
            return False
        return drawn == self.text

    def _restore(self, code: str) -> None:
        b = self.buffer
        b.apply([TextEdit(Range(Position(0, 0), end_of(b.text)), self.text + code)])
        self.redraws += 1
        t = b.text
        for v in self.views():
            self._select(v, t, [(len(code), len(code))], 0)
        self._on_redraw()


__all__ = ["Transcript", "end_of"]
