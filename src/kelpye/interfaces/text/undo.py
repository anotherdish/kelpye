"""Edit Groups, the unit of undo (CONTEXT.md). The Undo Tree itself is
core-only (``kelpye.implementations.core.interfaces.history``).
"""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import TextEdit

type Batch = tuple[TextEdit, ...]
"""Edits applied together, following TextEdit's batch semantics."""


@dataclass(frozen=True, slots=True)
class EditGroup:
    """Edits applied as one unit.

    ``batches`` are applied in order, each against the text the previous
    batch produced. ``inverse`` holds batches that, applied in order,
    restore the text from before the group.

    ``selections_before`` holds the Selections, from before the group, of
    the View that made the edits (if any). Undo restores them in the View
    that performs the undo; other Views map their Selections through the edits.

    ``step`` joins consecutive groups into one undo step (``Buffer.hold``):
    undo and redo move over a run of groups with the same tag at once.
    None for a group that is a step of its own.
    """

    batches: tuple[Batch, ...]
    inverse: tuple[Batch, ...]
    selections_before: SelectionSet | None = None
    step: int | None = None
