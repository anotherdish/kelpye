"""Text values and the read-only text view.

Positions count code points (Python ``str`` indices). Inside a Buffer, every
line break is ``"\\n"``; a lone ``"\\r"`` is an ordinary character. Text
never contains lone surrogates (U+D800–U+DFFF), which Rust strings can't
hold. ``TextEdit`` semantics are defined here; applying edits belongs to the
core (``kelpye.implementations.core.interfaces.storage``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from kelpye.interfaces.text.undo import Batch

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


class PositionEncoding(StrEnum):
    """The unit an external column counts (LSP ``PositionEncodingKind``)."""

    UTF8 = "utf-8"
    UTF16 = "utf-16"
    UTF32 = "utf-32"


@dataclass(frozen=True, slots=True, order=True)
class Position:
    """``line`` and ``col`` are 0-based and ``col`` counts code points.

    ``col == len(line text)`` is the end of the line. Raises ValueError if
    either value is negative or isn't an ``int`` (``bool`` is rejected).
    """

    line: int
    col: int

    def __post_init__(self) -> None:
        for value in (self.line, self.col):
            if type(value) is not int or value < 0:
                raise ValueError(f"invalid Position({self.line!r}, {self.col!r})")


@dataclass(frozen=True, slots=True)
class Range:
    """A half-open range ``[start, end)``. Raises ValueError if ``start > end``."""

    start: Position
    end: Position

    def __post_init__(self) -> None:
        if self.start > self.end:
            raise ValueError(f"Range start {self.start} is after end {self.end}")

    @property
    def empty(self) -> bool:
        return self.start == self.end


@dataclass(frozen=True, slots=True)
class TextEdit:
    """Replace ``range`` with ``text``.

    Inserting is an empty range; deleting is empty ``text``. ``text`` may
    contain ``"\\n"`` and ``"\\r"``. Raises ValueError if it contains a lone
    surrogate.

    A batch of edits is applied all at once, LSP style:

    - Every range refers to the text as it was *before* the batch. The list
      need not be sorted.
    - Ranges must not overlap. An empty range at the start or end of another
      range doesn't overlap it.
    - Edits with the same start are applied in list order, so several empty
      edits at one Position insert their text in list order, and an empty
      edit listed before a replacement at the same start inserts before the
      replacement's text.
    """

    range: Range
    text: str

    def __post_init__(self) -> None:
        if _LONE_SURROGATE.search(self.text):
            raise ValueError("TextEdit text contains a lone surrogate")


class Text(Protocol):
    """A read-only view of Buffer text. Every line has at least zero characters,
    and an empty text has exactly one line. Only ``"\\n"`` breaks lines.
    """

    @property
    def line_count(self) -> int: ...

    def line(self, index: int) -> str:
        """The line's text, without its ``"\\n"``. Raises IndexError if
        ``index`` is negative or past the last line.
        """
        ...

    def lines(self, start: int, stop: int) -> Sequence[str]:
        """Lines ``start`` up to but not including ``stop``, clamped to the
        text (a negative ``start`` clamps to 0). Empty when ``start >= stop``.
        Prefer this to calling ``line`` in a loop.
        """
        ...

    def slice(self, range: Range) -> str:
        """Raises ValueError if ``range`` isn't valid in this text."""
        ...

    def __str__(self) -> str:
        """The whole text, with lines joined by ``"\\n"``."""
        ...

    def offset_of(self, pos: Position) -> int:
        """A flat code-point offset. Raises ValueError for an invalid Position,
        including a column past the end of its line.
        """
        ...

    def position_at(self, offset: int) -> Position:
        """The inverse of ``offset_of``. The offset of a ``"\\n"`` is the end
        of its line. Raises ValueError if the offset is out of range.
        """
        ...

    def clamp(self, pos: Position) -> Position:
        """The nearest valid Position: the line is clamped first, then the
        column. Past the last line gives the last line with its column
        clamped, not the end of the text.
        """
        ...

    def to_units(self, positions: Sequence[Position], encoding: PositionEncoding) -> list[tuple[int, int]]:
        """Each Position as ``(line, col)`` with ``col`` counted in
        ``encoding``'s code units. Raises ValueError if a Position is invalid.
        """
        ...

    def from_units(self, units: Sequence[tuple[int, int]], encoding: PositionEncoding) -> list[Position]:
        """The inverse of ``to_units``, forgiving like ``clamp``: a column past
        its line's end is the line's end, a column inside a code point rounds
        down to its start, and a line past the last is the end of the text.
        Lines are this Text's lines (a lone ``"\\r"`` doesn't break one).
        Raises ValueError for a negative value or one past 32 bits.
        """
        ...

    def applied(self, batch: Batch) -> Text:
        """An immutable Text of this one with ``batch`` applied (see
        ``TextEdit``), sharing structure with it; this Text is unchanged.
        Raises ValueError as ``TextStorage.apply`` does.
        """
        ...
