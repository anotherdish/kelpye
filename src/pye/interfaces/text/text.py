"""Text values and the read-only text view (ADR 0007).

Positions count code points (Python ``str`` indices). Inside a Buffer, every
line ending is ``"\\n"``. ``TextEdit`` semantics are defined here; applying
edits belongs to the core (``pye.implementations.core.interfaces.storage``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True, order=True)
class Position:
    """``line`` and ``col`` are 0-based and ``col`` counts code points.

    ``col == len(line text)`` is the end of the line. Raises ValueError if
    either value is negative.
    """

    line: int
    col: int


@dataclass(frozen=True, slots=True)
class Range:
    """A half-open range ``[start, end)``. Raises ValueError if ``start > end``."""

    start: Position
    end: Position

    @property
    def empty(self) -> bool:
        return self.start == self.end


@dataclass(frozen=True, slots=True)
class TextEdit:
    """Replace ``range`` with ``text``.

    Inserting is an empty range; deleting is empty ``text``. ``text`` may
    contain ``"\\n"``. Raises ValueError if it contains ``"\\r"``.

    A batch of edits is applied all at once, LSP style:

    - Every range refers to the text as it was *before* the batch.
    - Ranges must not overlap. Several empty ranges at the same Position are
      allowed, and their text is inserted in list order.
    """

    range: Range
    text: str


class Text(Protocol):
    """A read-only view of Buffer text. Every line has at least zero characters,
    and an empty text has exactly one line.
    """

    @property
    def line_count(self) -> int: ...

    def line(self, index: int) -> str:
        """The line's text, without its ``"\\n"``. Raises IndexError if out of range."""
        ...

    def lines(self, start: int, stop: int) -> Sequence[str]:
        """Lines ``start`` up to but not including ``stop``, clamped to the
        text. Prefer this to calling ``line`` in a loop.
        """
        ...

    def slice(self, range: Range) -> str:
        """Raises ValueError if ``range`` isn't valid in this text."""
        ...

    def __str__(self) -> str:
        """The whole text, with lines joined by ``"\\n"``."""
        ...

    def offset_of(self, pos: Position) -> int:
        """A flat code-point offset. Raises ValueError for an invalid Position."""
        ...

    def position_at(self, offset: int) -> Position:
        """The inverse of ``offset_of``. Raises ValueError if the offset is out of range."""
        ...

    def clamp(self, pos: Position) -> Position:
        """The nearest valid Position: the line is clamped first, then the column."""
        ...
