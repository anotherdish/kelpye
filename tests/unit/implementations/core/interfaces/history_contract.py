"""The contract of ``UndoHistory`` (core-internal)."""

from abc import ABC, abstractmethod

from kelpye.implementations.core.interfaces.history import UndoHistory
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.text.undo import EditGroup

ORIGIN = Range(Position(0, 0), Position(0, 0))


def g(n: int) -> EditGroup:
    text = str(n)
    return EditGroup(
        batches=((TextEdit(ORIGIN, text),),),
        inverse=((TextEdit(Range(Position(0, 0), Position(0, len(text))), ""),),),
    )


class UndoHistoryContract(ABC):
    @abstractmethod
    def make(self) -> UndoHistory: ...

    def test_new_history_current_is_root(self) -> None:
        h = self.make()
        assert h.root.group is None and h.root.parent is None and h.current.group is None
        assert list(h.root.children) == []

    def test_undo_at_root_returns_none_and_stays(self) -> None:
        h = self.make()
        assert h.undo() is None and h.current.group is None

    def test_redo_without_children_returns_none(self) -> None:
        h = self.make()
        h.commit(g(1))
        assert h.redo() is None and h.current.group == g(1)

    def test_commit_adds_newest_child_and_moves_current(self) -> None:
        h = self.make()
        node = h.commit(g(1))
        assert node.group == g(1) and h.current.group == g(1)
        assert [c.group for c in h.root.children] == [g(1)]

    def test_undo_returns_current_group_and_moves_to_parent(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.commit(g(2))
        assert h.undo() == g(2) and h.current.group == g(1)

    def test_redo_returns_newest_child_group_and_moves(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.undo()
        assert h.redo() == g(1) and h.current.group == g(1)

    def test_undo_redo_roundtrip_sequence(self) -> None:
        h = self.make()
        for n in (1, 2, 3):
            h.commit(g(n))
        assert [h.undo(), h.undo(), h.undo(), h.undo()] == [g(3), g(2), g(1), None]
        assert [h.redo(), h.redo(), h.redo(), h.redo()] == [g(1), g(2), g(3), None]

    def test_commit_after_undo_branches_and_keeps_old_branch(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.undo()
        h.commit(g(2))
        assert [c.group for c in h.root.children] == [g(1), g(2)]
        assert h.current.group == g(2)

    def test_redo_after_branch_follows_newest(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.undo()
        h.commit(g(2))
        h.undo()
        assert h.redo() == g(2)

    def test_children_parent_links_consistent(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.commit(g(2))
        h.undo()
        h.commit(g(3))
        first = h.root.children[0]
        assert [c.group for c in first.children] == [g(2), g(3)]
        for child in first.children:
            assert child.parent is not None and child.parent.group == g(1)
        assert h.current.parent is not None and h.current.parent.group == g(1)

    def test_seq_orders_nodes_as_made(self) -> None:
        h = self.make()
        a = h.commit(g(1))
        h.undo()
        b = h.commit(g(2))
        assert h.root.seq == 0 and 0 < a.seq < b.seq

    def test_retract_drops_a_leaf_and_leaves_no_redo(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.commit(g(2))
        assert h.retract() == g(2)
        assert h.current.group == g(1) and list(h.current.children) == []
        assert h.redo() is None

    def test_retract_refuses_the_root_and_inner_nodes(self) -> None:
        h = self.make()
        assert h.retract() is None
        h.commit(g(1))
        h.commit(g(2))
        h.undo()
        assert h.retract() is None and h.current.group == g(1)

    def test_travel_crosses_branches_in_creation_order(self) -> None:
        h = self.make()
        h.commit(g(1))
        h.undo()
        h.commit(g(2))  # a second branch from the root
        assert h.travel(-1) == [(g(2), True), (g(1), False)]
        assert h.travel(-1) == [(g(1), True)]
        assert h.current.group is None
        assert h.travel(-1) == []
        assert h.travel(1) == [(g(1), False)]
        assert h.travel(1) == [(g(1), True), (g(2), False)]
        assert h.travel(5) == []

    def test_travel_counts_a_tagged_run_as_one_state(self) -> None:
        h = self.make()
        for n in (1, 2):
            h.commit(EditGroup(g(n).batches, g(n).inverse, step=7))
        h.commit(g(3))
        moved = h.travel(-1)
        assert [back for _, back in moved] == [True]
        moved = h.travel(-1)
        assert [back for _, back in moved] == [True, True] and h.current.group is None
