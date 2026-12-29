"""What a View draws while it peeks at a Buffer (``View.peek``).

A ``PeekImpl`` is a View of the Buffer that only the Frame knows: it has the
id, Scope and place of the View it is drawn in, so rows, wrapping, layers and
view decorators work as in any View, but it is in no Layout. Nothing that
acts on Views (focus, input, Extensions, Events, the recently shown order,
a terminal's size) finds the Buffer there. ``ViewImpl.drawn`` is the way in.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from kelpye.implementations.core.embeds import TermLine
from kelpye.implementations.core.owners import running
from kelpye.implementations.core.view import ViewImpl
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.text.undo import Batch
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.terminals import LiveTerminalImpl


class PeekImpl(ViewImpl):
    """Implements ``Peek``."""

    def __init__(self, outer: ViewImpl, buffer: BufferImpl, at: Position | None) -> None:
        if buffer.masked or buffer.type.is_a(PROMPT):
            raise ValueError(f"{buffer.name} may hold a secret and can't be peeked at")
        super().__init__(outer.core, outer.client, buffer, opener=None, face=outer.face)
        self._id = outer.id
        self._outer = outer
        self._terminal: LiveTerminalImpl | None = None
        self._scrolled: int | None = None  # the ``Mark.line`` drawn first; None: live, the last rows
        if at is None and (terminal := self.core.terminals.get(buffer)) is not None:
            self._terminal, self._embed = terminal, terminal.embed
            terminal.screen()
        owner = running()
        self._untrack: Callable[[], None] = owner.track(self.close) if owner is not None else lambda: None
        if at is not None:
            self.scroll_to(buffer.text.clamp(at).line)
            self.scroll_rows(-(self.height // 2))

    def _with_initial(self) -> tuple[ViewType, ...]:
        return ()  # nobody uses the Buffer here

    def _edited(self, batch: Batch) -> None:
        super()._edited(batch)
        self._top_line = min(self._top_line, self._buffer.text.line_count - 1)

    def _reveal(self, pos: Position, height: int, width: int) -> None:
        pass  # it has no cursor to keep in sight

    def scroll_rows(self, rows: int) -> int:
        t = self._terminal
        if t is None:
            return super().scroll_rows(rows)
        first, last = t.scroll_range(self.height)
        now = last if self._scrolled is None else min(max(self._scrolled, first), last)
        to = min(max(now + rows, first), last)
        self._scrolled = to if to < last else None
        self.core.invalidate()
        return to - now

    def term_lines(self, height: int) -> Sequence[TermLine]:
        """The rows of the terminal drawn in a text area ``height`` rows high."""
        assert self._terminal is not None
        return self._terminal.lines_from(self._scrolled, height)

    def close(self) -> None:
        if self.closed:
            return
        self.detach_buffer()
        self._untrack()
        self._outer.peek_closed(self)
