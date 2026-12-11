"""Selections and Selection Sets (ADR 0007).

These are shared value types, so their behaviour is implemented in this
module. Its contract tests define that behaviour.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pye.interfaces.text.text import Position, Range, TextEdit


def map_position(pos: Position, edits: Sequence[TextEdit]) -> Position:
    """Where ``pos`` ends up after a batch of ``edits`` (see TextEdit) is applied.

    For each edit with range ``[s, e)``:

    - ``pos < s``: unchanged.
    - ``pos == s``: stays before the new text. This holds for every edit,
      not only insertions.
    - ``s < pos <= e``: moves to the end of the new text.
    - ``pos > e``: shifted by the edit's change in size.
    """
    raise NotImplementedError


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

    - ``selections`` is not empty.
    - Selections are sorted by ``range.start``.
    - No two Selections overlap or are identical cursors.
    - ``0 <= primary < len(selections)``.

    Ranges that only touch end to end are allowed. Use ``of`` to normalize
    arbitrary input.
    """

    selections: tuple[Selection, ...]
    primary: int = 0

    @classmethod
    def of(cls, selections: Sequence[Selection], primary: int = 0) -> SelectionSet:
        """Sort the Selections and merge overlapping ones and identical cursors.

        A merged Selection is primary if any of its parts was. Raises
        ValueError if ``selections`` is empty or ``primary`` is out of range.
        """
        raise NotImplementedError

    @classmethod
    def cursor(cls, at: Position) -> SelectionSet:
        raise NotImplementedError

    @property
    def main(self) -> Selection:
        return self.selections[self.primary]

    def map_through(self, edits: Sequence[TextEdit]) -> SelectionSet:
        """Map each anchor and head with ``map_position``, then normalize with ``of``."""
        raise NotImplementedError
