"""The Python reference TextStorage: a tuple of lines (ADR 0007).

Each ``apply`` builds a new tuple, sharing the line strings it didn't touch,
so a snapshot is just the current tuple.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
from itertools import accumulate

from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.text.undo import Batch


class LinesText:
    """An immutable Text over a tuple of lines."""

    def __init__(self, text: str = "") -> None:
        self._lines: tuple[str, ...] = tuple(text.split("\n"))

    @classmethod
    def _of(cls, lines: tuple[str, ...]) -> LinesText:
        t = cls.__new__(cls)
        t._lines = lines
        return t

    @property
    def line_count(self) -> int:
        return len(self._lines)

    def line(self, index: int) -> str:
        if not 0 <= index < len(self._lines):
            raise IndexError(f"line {index} is out of range")
        return self._lines[index]

    def lines(self, start: int, stop: int) -> Sequence[str]:
        return self._lines[max(start, 0) : max(stop, 0)]

    def slice(self, range: Range) -> str:
        self._check(range.start)
        self._check(range.end)
        (sl, sc), (el, ec) = (range.start.line, range.start.col), (range.end.line, range.end.col)
        if sl == el:
            return self._lines[sl][sc:ec]
        return "\n".join((self._lines[sl][sc:], *self._lines[sl + 1 : el], self._lines[el][:ec]))

    def __str__(self) -> str:
        return "\n".join(self._lines)

    def offset_of(self, pos: Position) -> int:
        self._check(pos)
        return self._starts[pos.line] + pos.col

    def position_at(self, offset: int) -> Position:
        starts = self._starts
        if not 0 <= offset <= starts[-1] + len(self._lines[-1]):
            raise ValueError(f"offset {offset} is out of range")
        lo, hi = 0, len(starts) - 1
        while lo < hi:  # the last line starting at or before offset
            mid = (lo + hi + 1) // 2
            if starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return Position(lo, offset - starts[lo])

    def clamp(self, pos: Position) -> Position:
        line = min(pos.line, len(self._lines) - 1)
        return Position(line, min(pos.col, len(self._lines[line])))

    @cached_property
    def _starts(self) -> list[int]:
        """The offset of each line's first character."""
        return [0, *accumulate(len(line) + 1 for line in self._lines[:-1])]

    def _check(self, pos: Position) -> None:
        if pos.line >= len(self._lines) or pos.col > len(self._lines[pos.line]):
            raise ValueError(f"{pos} is not in the text")


class LinesStorage(LinesText):
    def snapshot(self) -> LinesText:
        return LinesText._of(self._lines)

    def apply(self, batch: Batch) -> Batch:
        edits = sorted(batch, key=lambda e: e.range.start)  # stable: same start keeps list order
        olds = self._validate(edits)
        if not edits:
            return ()
        old = self._lines
        at = Position(edits[0].range.start.line, 0)  # how far the old text has been consumed
        out: list[str] = list(old[: at.line])
        pending = ""  # the output line being built
        inverse: list[TextEdit] = []

        def copy_to(end: Position) -> None:
            nonlocal pending
            if end.line == at.line:
                pending += old[at.line][at.col : end.col]
            else:
                out.append(pending + old[at.line][at.col :])
                out.extend(old[at.line + 1 : end.line])
                pending = old[end.line][: end.col]

        for edit, old_text in zip(edits, olds):
            if edit.range.start > at:
                copy_to(edit.range.start)
                at = edit.range.start
            start = Position(len(out), len(pending))
            first, *rest = edit.text.split("\n")
            pending += first
            for part in rest:
                out.append(pending)
                pending = part
            inverse.append(TextEdit(Range(start, Position(len(out), len(pending))), old_text))
            at = max(at, edit.range.end)
        out.append(pending + old[at.line][at.col :])
        out.extend(old[at.line + 1 :])
        self._lines = tuple(out)
        self.__dict__.pop("_starts", None)
        return tuple(inverse)

    def _validate(self, edits: list[TextEdit]) -> list[str]:
        """Check the sorted batch and return each edit's replaced text."""
        olds = [self.slice(e.range) for e in edits]  # raises for invalid positions
        last: Range | None = None  # the latest non-empty range
        for e in edits:
            r = e.range
            if last is not None and (last.start < r.start < last.end if r.empty else last.end > r.start):
                raise ValueError(f"edit ranges overlap: {last} and {r}")
            if not r.empty:
                last = r
        return olds
