"""The Undo Tree: a Buffer's history of Edit Groups (CONTEXT.md). Only the
Buffer uses it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from kelpye.interfaces.text.undo import EditGroup


class UndoNode(Protocol):
    @property
    def group(self) -> EditGroup | None:
        """None only at the root, the state before any edit."""
        ...

    @property
    def parent(self) -> UndoNode | None: ...

    @property
    def children(self) -> Sequence[UndoNode]:
        """Oldest first. The newest child is the one ``redo`` follows."""
        ...

    @property
    def seq(self) -> int:
        """When the node was made: 0 for the root, then increasing with
        each commit. Unique within one history; never reused, even after
        ``retract``.
        """
        ...


class UndoHistory(Protocol):
    """Undoing and then committing a new group starts a new branch. Earlier
    branches are kept.

    Undo and redo move ``current`` and return the group the Buffer must
    apply. They never change text and never record anything themselves.
    Redo follows the newest child, so after a branch, earlier branches are
    reachable only through ``children``.

    Nodes may be fresh objects on each access: compare them by navigation
    and ``group``, not identity. ``children`` is a snapshot.
    """

    @property
    def root(self) -> UndoNode: ...

    @property
    def current(self) -> UndoNode: ...

    def commit(self, group: EditGroup) -> UndoNode:
        """Add ``group`` as the newest child of ``current`` and make it current."""
        ...

    def undo(self) -> EditGroup | None:
        """Move to the parent. Returns the step's group, whose ``inverse`` the
        Buffer applies, or None at the root.
        """
        ...

    def redo(self) -> EditGroup | None:
        """Move to the newest child. Returns its group, whose ``batches`` the
        Buffer applies again, or None if there are no children.
        """
        ...

    def retract(self) -> EditGroup | None:
        """Drop ``current`` from the tree, if it has no children and isn't
        the root, and move to its parent. Returns its group, whose
        ``inverse`` the Buffer applies, or None and changes nothing. No
        redo branch is left.
        """
        ...

    def travel(self, steps: int) -> Sequence[tuple[EditGroup, bool]]:
        """Move ``steps`` states through the tree in the order they were
        made (vim's ``g-``/``g+``), crossing branches: up to the common
        ancestor, then down to the target. A state is the root or a node
        that ends an undo step (no child continues its group's ``step``).
        Clamped to the oldest and newest state.

        Returns the groups to apply, in order, each with True when its
        ``inverse`` applies (moving up) and False for its ``batches``.
        Empty when there is nowhere to go.
        """
        ...
