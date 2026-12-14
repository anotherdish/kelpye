"""Selections and Selection Sets (ADR 0007).

These are shared value types, so their behaviour is implemented in this
module. Its contract tests define that behaviour.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kelpye.interfaces.text.text import Position, Range, TextEdit


def map_position(pos: Position, edits: Sequence[TextEdit]) -> Position:
    """Where ``pos`` ends up after a batch of ``edits`` (see TextEdit) is applied.

    Each rule compares ``pos`` with an edit's range ``[s, e)`` in the text
    before the batch, and the effects of all edits add up:

    - ``pos < s``: not moved by this edit.
    - ``pos == s``, including several empty edits at ``pos``: stays before
      that edit's new text. This holds for every edit, not only insertions.
    - ``s < pos <= e``: moves to the end of the new text.
    - ``pos > e``: if ``pos`` is on ``e``'s line, its line becomes the new
      end's line and its column moves by (new end column − ``e.col``);
      otherwise its line moves by the edit's change in line count.

    So a cursor at an insertion point stays before the inserted text; a
    command that types moves its own View's Selections afterwards.
    Raises ValueError if ranges overlap.
    """
    ordered = sorted(edits, key=lambda edit: (edit.range.start, edit.range.end))
    for before, after in zip(ordered, ordered[1:]):
        if before.range.end > after.range.start:
            raise ValueError(f"overlapping edits: {before.range} and {after.range}")

    # A pre-batch Position past every edit seen so far moves down by
    # ``line_delta``; on ``shifted_line`` its column also moves by ``col_delta``.
    line_delta, shifted_line, col_delta = 0, -1, 0

    def moved(p: Position) -> Position:
        col = p.col + col_delta if p.line == shifted_line else p.col
        return Position(p.line + line_delta, col)

    for edit in ordered:
        start, end = edit.range.start, edit.range.end
        if pos <= start:
            break
        new_start = moved(start)
        *above, last = edit.text.split("\n")
        if above:
            new_end = Position(new_start.line + len(above), len(last))
        else:
            new_end = Position(new_start.line, new_start.col + len(last))
        if pos <= end:
            return new_end
        line_delta = new_end.line - end.line
        shifted_line, col_delta = end.line, new_end.col - end.col
    return moved(pos)


@dataclass(frozen=True, slots=True)
class Selection:
    """``head`` is where the cursor is drawn. When ``anchor == head`` the
    Selection is just a cursor.
    """

    anchor: Position
    head: Position

    @property
    def range(self) -> Range:
        lo, hi = sorted((self.anchor, self.head))
        return Range(lo, hi)


@dataclass(frozen=True, slots=True)
class SelectionSet:
    """Invariants, checked when constructed (ValueError otherwise):

    - ``selections`` is a non-empty tuple.
    - Selections are sorted by ``(range.start, range.end)``.
    - No two Selections overlap. Two overlap if their ranges share a
      position, if they are identical cursors, or if a cursor lies strictly
      inside a range. Ranges that only touch end to end, and a cursor at a
      range's edge, don't overlap.
    - ``0 <= primary < len(selections)``.

    Use ``of`` to normalize arbitrary input.
    """

    selections: tuple[Selection, ...]
    primary: int = 0

    def __post_init__(self) -> None:
        if type(self.selections) is not tuple or not self.selections:
            raise ValueError("selections must be a non-empty tuple")
        if type(self.primary) is not int or not 0 <= self.primary < len(self.selections):
            raise ValueError(f"primary {self.primary!r} is out of range")
        for before, after in zip(self.selections, self.selections[1:]):
            if _sort_key(before.range) > _sort_key(after.range):
                raise ValueError("selections are not sorted")
            if _overlap(before.range, after.range):
                raise ValueError(f"selections overlap: {before} and {after}")

    @classmethod
    def of(cls, selections: Sequence[Selection], primary: int = 0) -> SelectionSet:
        """Sort the Selections and merge overlapping ones (transitively).

        A merged Selection spans the union of its parts. It keeps the
        direction of the primary part if there is one, otherwise of its first
        part in input order (a cursor counts as forward), and it is primary
        if any of its parts was. Raises ValueError if ``selections`` is empty
        or ``primary`` is out of range.
        """
        if not selections:
            raise ValueError("selections must not be empty")
        if not 0 <= primary < len(selections):
            raise ValueError(f"primary {primary!r} is out of range")

        # Groups of input indices, each merged into one Selection.
        order = sorted(range(len(selections)), key=lambda i: _sort_key(selections[i].range))
        groups: list[tuple[Range, list[int]]] = []
        for i in order:
            r = selections[i].range
            if groups and _overlap(groups[-1][0], r):
                union, parts = groups[-1]
                groups[-1] = (Range(union.start, max(union.end, r.end)), parts + [i])
            else:
                groups.append((r, [i]))

        merged: list[Selection] = []
        new_primary = 0
        for union, parts in groups:
            leader = primary if primary in parts else min(parts)
            sel = selections[leader]
            backward = sel.head < sel.anchor
            merged.append(
                Selection(union.end, union.start) if backward else Selection(union.start, union.end)
            )
            if primary in parts:
                new_primary = len(merged) - 1
        return cls(tuple(merged), new_primary)

    @classmethod
    def cursor(cls, at: Position) -> SelectionSet:
        return cls((Selection(at, at),))

    @property
    def main(self) -> Selection:
        return self.selections[self.primary]

    def map_through(self, edits: Sequence[TextEdit]) -> SelectionSet:
        """Map each anchor and head with ``map_position``, then normalize with ``of``."""
        mapped = [
            Selection(map_position(s.anchor, edits), map_position(s.head, edits))
            for s in self.selections
        ]
        return SelectionSet.of(mapped, self.primary)


def _sort_key(r: Range) -> tuple[Position, Position]:
    return (r.start, r.end)


def _overlap(first: Range, second: Range) -> bool:
    """Whether two ranges overlap, ``first`` sorting no later than ``second``:
    they share a position, are identical cursors, or one is a cursor strictly
    inside the other.
    """
    return second.start < first.end or first == second
