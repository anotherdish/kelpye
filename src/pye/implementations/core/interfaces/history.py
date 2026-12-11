"""The Undo Tree: a Buffer's history of Edit Groups (CONTEXT.md). Only the
Buffer uses it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pye.interfaces.text.undo import EditGroup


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


class UndoHistory(Protocol):
    """Undoing and then committing a new group starts a new branch. Earlier
    branches are kept.

    Undo and redo move ``current`` and return the group the Buffer must
    apply. They never change text and never record anything themselves.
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
