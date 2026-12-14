"""The contract of ``TextStorage`` (core-internal, ADR 0007/0008). The
Python reference and the Rust rope both subclass ``TextStorageContract`` and
``TextStorageSnapshotContract``.
"""

from abc import abstractmethod

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.core.interfaces.storage import TextStorage
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from tests.unit.interfaces.text.text_contract import CONTRACT, TextContract

P = Position


def E(sl: int, sc: int, el: int, ec: int, text: str) -> TextEdit:
    return TextEdit(Range(P(sl, sc), P(el, ec)), text)


# A test-owned oracle: positions and batches by flat offset on a str.
def pos_of(s: str, offset: int) -> Position:
    before = s[:offset]
    return P(before.count("\n"), offset - (before.rfind("\n") + 1))


def apply_flat(s: str, edits: list[tuple[int, int, str]]) -> str:
    out, at = [], 0
    for start, end, text in sorted(edits, key=lambda e: e[0]):  # stable: same start keeps list order
        out += [s[at:start], text]
        at = end
    return "".join(out) + s[at:]


@st.composite
def batches(draw: st.DrawFn) -> tuple[str, list[tuple[int, int, str]]]:
    s = draw(st.text(st.sampled_from("ab\n\r"), max_size=16))
    cuts = sorted(draw(st.lists(st.integers(0, len(s)), max_size=8)))
    edits = [(a, b, draw(st.text(st.sampled_from("xy\n"), max_size=3))) for a, b in zip(cuts[::2], cuts[1::2])]
    return s, draw(st.permutations(edits)) if all(a != b for a, b, _ in edits) else edits


def to_batch(s: str, edits: list[tuple[int, int, str]]) -> tuple[TextEdit, ...]:
    return tuple(TextEdit(Range(pos_of(s, a), pos_of(s, b)), t) for a, b, t in edits)


class TextStorageContract(TextContract):
    @abstractmethod
    def make(self, s: str) -> TextStorage: ...

    def make_text(self, s: str) -> Text:
        return self.make(s)

    def test_apply_empty_batch_returns_empty_and_no_change(self) -> None:
        t = self.make("ab")
        assert tuple(t.apply(())) == () and str(t) == "ab"

    def test_apply_insert_delete_replace(self) -> None:
        t = self.make("hello world")
        t.apply((E(0, 5, 0, 5, ","),))
        t.apply((E(0, 0, 0, 1, "J"),))
        t.apply((E(0, 6, 0, 12, ""),))
        assert str(t) == "Jello,"

    def test_apply_ranges_use_pre_batch_coordinates(self) -> None:
        t = self.make("abcdef")
        t.apply((E(0, 0, 0, 0, "XX\n"), E(0, 4, 0, 6, "")))
        assert str(t) == "XX\nabcd"

    def test_apply_order_independent_except_same_start(self) -> None:
        a, b = self.make("abcdef"), self.make("abcdef")
        edits = (E(0, 0, 0, 1, "1"), E(0, 3, 0, 4, "2"), E(0, 5, 0, 5, "3"))
        a.apply(edits)
        b.apply(tuple(reversed(edits)))
        assert str(a) == str(b) == "1bc2e3f"

    def test_apply_same_position_inserts_in_list_order(self) -> None:
        t = self.make("ab")
        t.apply((E(0, 1, 0, 1, "x"), E(0, 1, 0, 1, "y")))
        assert str(t) == "axyb"

    def test_apply_empty_edit_before_replacement_at_same_start(self) -> None:
        t = self.make("abc")
        t.apply((E(0, 1, 0, 1, "<"), E(0, 1, 0, 2, "B")))
        assert str(t) == "a<Bc"

    def test_apply_touching_ranges_allowed(self) -> None:
        t = self.make("abcd")
        t.apply((E(0, 0, 0, 2, "X"), E(0, 2, 0, 4, "Y"), E(0, 4, 0, 4, "Z")))
        assert str(t) == "XYZ"

    def test_apply_overlap_raises_and_changes_nothing(self) -> None:
        t = self.make("abcd")
        with pytest.raises(ValueError):
            t.apply((E(0, 0, 0, 3, "X"), E(0, 2, 0, 4, "Y")))
        assert str(t) == "abcd"

    @pytest.mark.parametrize("edit", [E(0, 0, 0, 5, ""), E(0, 0, 2, 0, ""), E(0, 9, 0, 9, "x")])
    def test_apply_invalid_range_raises_and_changes_nothing(self, edit: TextEdit) -> None:
        t = self.make("abcd\nx")
        with pytest.raises(ValueError):
            t.apply((E(0, 0, 0, 0, "ok"), edit))
        assert str(t) == "abcd\nx"

    def test_carriage_return_survives_delete_and_undo(self) -> None:
        t = self.make("a\rb")
        inverse = t.apply((E(0, 1, 0, 2, ""),))
        t.apply(inverse)
        assert str(t) == "a\rb"

    def test_inverse_ranges_valid_in_new_text(self) -> None:
        t = self.make("abc\ndef")
        inverse = t.apply((E(0, 1, 1, 1, "XY"),))
        t.apply(inverse)
        assert str(t) == "abc\ndef"

    def test_snapshot_unaffected_by_later_apply(self) -> None:
        t = self.make("abc\ndef")
        snap = t.snapshot()
        t.apply((E(0, 0, 1, 3, "z"),))
        assert str(snap) == "abc\ndef" and snap.line_count == 2 and snap.line(1) == "def"

    @CONTRACT
    @given(batches())
    def test_prop_apply_matches_str_oracle(self, batch: tuple[str, list]) -> None:
        s, edits = batch
        t = self.make(s)
        t.apply(to_batch(s, edits))
        assert str(t) == apply_flat(s, edits)

    @CONTRACT
    @given(batches())
    def test_prop_inverse_restores_exactly(self, batch: tuple[str, list]) -> None:
        s, edits = batch
        t = self.make(s)
        t.apply(t.apply(to_batch(s, edits)))
        assert str(t) == s

    @CONTRACT
    @given(batches())
    def test_prop_inverse_of_inverse_reapplies(self, batch: tuple[str, list]) -> None:
        s, edits = batch
        t = self.make(s)
        inverse = t.apply(to_batch(s, edits))
        t.apply(t.apply(inverse))
        assert str(t) == apply_flat(s, edits)

    @CONTRACT
    @given(batches())
    def test_prop_inverse_is_valid_batch(self, batch: tuple[str, list]) -> None:
        s, edits = batch
        t = self.make(s)
        inverse = t.apply(to_batch(s, edits))
        snap = t.snapshot()
        ranges = sorted((snap.offset_of(e.range.start), snap.offset_of(e.range.end)) for e in inverse)
        assert all(b1 <= a2 for (_, b1), (a2, _) in zip(ranges, ranges[1:]))


class TextStorageSnapshotContract(TextContract):
    """``snapshot()`` satisfies Text and never changes afterwards."""

    @abstractmethod
    def make(self, s: str) -> TextStorage: ...

    def make_text(self, s: str) -> Text:
        return self.make(s).snapshot()
