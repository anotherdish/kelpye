"""map_position, Selection and SelectionSet (kelpye.interfaces.text.selection)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range, TextEdit

P = Position


def E(sl: int, sc: int, el: int, ec: int, text: str) -> TextEdit:
    return TextEdit(Range(P(sl, sc), P(el, ec)), text)


def S(al: int, ac: int, hl: int, hc: int) -> Selection:
    return Selection(P(al, ac), P(hl, hc))


def C(line: int, col: int) -> Selection:
    return Selection(P(line, col), P(line, col))


# --- map_position ------------------------------------------------------------


def test_map_before_edit_unchanged() -> None:
    assert map_position(P(0, 1), [E(0, 5, 0, 7, "xyz")]) == P(0, 1)


def test_map_at_start_stays_before_insert() -> None:
    assert map_position(P(0, 2), [E(0, 2, 0, 2, "abc")]) == P(0, 2)


def test_map_at_start_stays_before_replacement() -> None:
    assert map_position(P(0, 2), [E(0, 2, 0, 4, "abc")]) == P(0, 2)


def test_map_inside_range_moves_to_end_of_new_text() -> None:
    assert map_position(P(0, 3), [E(0, 2, 0, 6, "ab\ncd")]) == P(1, 2)


def test_map_at_end_moves_to_end_of_new_text() -> None:
    assert map_position(P(0, 6), [E(0, 2, 0, 6, "x")]) == P(0, 3)


def test_map_inside_deletion_collapses_to_start() -> None:
    assert map_position(P(1, 1), [E(0, 2, 2, 0, "")]) == P(0, 2)


def test_map_after_edit_same_line_shifts_col() -> None:
    assert map_position(P(0, 8), [E(0, 2, 0, 4, "abcde")]) == P(0, 11)


def test_map_after_multiline_edit_shifts_line_and_col() -> None:
    # "ab[cd]ef" -> "ab" + "1\n22" + "ef": col 6 on line 0 is now col 4 on line 1
    assert map_position(P(0, 6), [E(0, 2, 0, 4, "1\n22")]) == P(1, 4)


def test_map_after_edit_on_earlier_line_shifts_line_only() -> None:
    assert map_position(P(5, 3), [E(1, 0, 3, 2, "x\n")]) == P(4, 3)


def test_map_batch_effects_accumulate_in_pre_batch_coordinates() -> None:
    edits = [E(0, 0, 0, 0, "ab"), E(0, 4, 0, 6, "")]
    assert map_position(P(0, 8), edits) == P(0, 8)


def test_map_unsorted_batch_same_as_sorted() -> None:
    edits = [E(2, 0, 2, 1, "xyz"), E(0, 1, 0, 1, "\n"), E(1, 3, 1, 5, "")]
    pos = P(2, 4)
    assert map_position(pos, edits) == map_position(pos, sorted(edits, key=lambda e: e.range.start))


def test_map_multiple_inserts_at_pos_stays_before_all() -> None:
    assert map_position(P(0, 3), [E(0, 3, 0, 3, "a"), E(0, 3, 0, 3, "bc")]) == P(0, 3)


def test_map_multiple_inserts_before_pos_shift_by_total() -> None:
    assert map_position(P(0, 5), [E(0, 1, 0, 1, "a"), E(0, 1, 0, 1, "bc")]) == P(0, 8)


def test_map_touching_replacements() -> None:
    # [0,2) and [2,4) touch at 2: inside the first's (s, e], so its end.
    edits = [E(0, 0, 0, 2, "xyz"), E(0, 2, 0, 4, "q")]
    assert map_position(P(0, 2), edits) == P(0, 3)


def test_map_rejects_overlapping_batch() -> None:
    with pytest.raises(ValueError):
        map_position(P(0, 0), [E(0, 0, 0, 3, "a"), E(0, 2, 0, 4, "b")])


# A tiny oracle over one-line strings, so properties don't depend on the
# implementation: edits are (start, end, text) offsets with no newlines.
def _apply_flat(s: str, edits: list[tuple[int, int, str]]) -> str:
    out, at = [], 0
    for start, end, text in sorted(edits, key=lambda e: e[0]):
        out += [s[at:start], text]
        at = end
    return "".join(out) + s[at:]


@st.composite
def _flat_batch(draw: st.DrawFn) -> tuple[str, list[tuple[int, int, str]]]:
    s = draw(st.text("abc", max_size=12))
    cuts = sorted(draw(st.lists(st.integers(0, len(s)), max_size=6)))
    # Consecutive pairs of sorted cuts never overlap; they may touch.
    pairs = zip(cuts[::2], cuts[1::2])
    return s, [(a, b, draw(st.text("XY", max_size=3))) for a, b in pairs]


def _to_edits(edits: list[tuple[int, int, str]]) -> list[TextEdit]:
    return [E(0, a, 0, b, t) for a, b, t in edits]


@given(_flat_batch(), st.data())
def test_prop_map_is_monotonic(batch: tuple[str, list], data: st.DataObject) -> None:
    s, edits = batch
    p = data.draw(st.integers(0, len(s)))
    q = data.draw(st.integers(p, len(s)))
    assert map_position(P(0, p), _to_edits(edits)) <= map_position(P(0, q), _to_edits(edits))


@given(_flat_batch(), st.data())
def test_prop_untouched_char_is_preserved(batch: tuple[str, list], data: st.DataObject) -> None:
    s, edits = batch
    if not s:
        return
    p = data.draw(st.integers(0, len(s) - 1))
    if any(a <= p <= b for a, b, _ in edits):
        return
    new = _apply_flat(s, edits)
    mapped = map_position(P(0, p), _to_edits(edits))
    assert new[mapped.col] == s[p]


@given(st.integers(0, 50), st.integers(0, 50))
def test_prop_empty_batch_is_identity(line: int, col: int) -> None:
    assert map_position(P(line, col), []) == P(line, col)


# --- Selection ---------------------------------------------------------------


def test_selection_range_orders_anchor_head() -> None:
    assert S(2, 0, 1, 4).range == Range(P(1, 4), P(2, 0))


def test_cursor_has_empty_range() -> None:
    assert C(3, 3).range.empty


# --- SelectionSet invariants -------------------------------------------------


def test_set_rejects_empty() -> None:
    with pytest.raises(ValueError):
        SelectionSet(())


def test_set_rejects_unsorted() -> None:
    with pytest.raises(ValueError):
        SelectionSet((C(1, 0), C(0, 0)))


def test_set_rejects_overlap() -> None:
    with pytest.raises(ValueError):
        SelectionSet((S(0, 0, 0, 3), S(0, 2, 0, 5)))


def test_set_rejects_identical_cursors() -> None:
    with pytest.raises(ValueError):
        SelectionSet((C(0, 1), C(0, 1)))


def test_set_rejects_cursor_strictly_inside_range() -> None:
    with pytest.raises(ValueError):
        SelectionSet((S(0, 0, 0, 4), C(0, 2)))


@pytest.mark.parametrize("primary", [-1, 1])
def test_set_rejects_primary_out_of_range_incl_negative(primary: int) -> None:
    with pytest.raises(ValueError):
        SelectionSet((C(0, 0),), primary)


def test_set_rejects_list() -> None:
    with pytest.raises(ValueError):
        SelectionSet([C(0, 0)])  # type: ignore[arg-type]


def test_set_allows_touching_ranges() -> None:
    SelectionSet((S(0, 0, 0, 2), S(0, 2, 0, 4)))


def test_set_allows_cursor_at_range_edge() -> None:
    SelectionSet((C(0, 0), S(0, 0, 0, 2), C(0, 2)))


# --- SelectionSet.of ---------------------------------------------------------


def test_of_sorts() -> None:
    assert SelectionSet.of([C(2, 0), C(0, 0), C(1, 0)]).selections == (C(0, 0), C(1, 0), C(2, 0))


def test_of_merges_overlapping() -> None:
    assert SelectionSet.of([S(0, 0, 0, 3), S(0, 2, 0, 5)]).selections == (S(0, 0, 0, 5),)


def test_of_merges_transitively() -> None:
    merged = SelectionSet.of([S(0, 0, 0, 3), S(0, 6, 0, 9), S(0, 2, 0, 7)])
    assert merged.selections == (S(0, 0, 0, 9),)


def test_of_merges_identical_cursors() -> None:
    assert SelectionSet.of([C(0, 1), C(0, 1)]).selections == (C(0, 1),)


def test_of_merges_cursor_strictly_inside_range() -> None:
    assert SelectionSet.of([S(0, 0, 0, 4), C(0, 2)]).selections == (S(0, 0, 0, 4),)


def test_of_keeps_touching_and_edge_cursors() -> None:
    sels = (C(0, 0), S(0, 0, 0, 2), S(0, 2, 0, 4), C(0, 4))
    assert SelectionSet.of(list(reversed(sels))).selections == sels


def test_of_primary_follows_merge() -> None:
    result = SelectionSet.of([C(5, 0), S(0, 0, 0, 3), S(0, 2, 0, 5)], primary=2)
    assert result.main == S(0, 0, 0, 5)
    assert result.selections == (S(0, 0, 0, 5), C(5, 0))


def test_of_merged_direction_follows_primary_part() -> None:
    backward, forward = S(0, 3, 0, 0), S(0, 2, 0, 5)
    assert SelectionSet.of([forward, backward], primary=1).main == S(0, 5, 0, 0)
    assert SelectionSet.of([backward, forward], primary=1).main == S(0, 0, 0, 5)


def test_of_merged_direction_without_primary_uses_first_in_input() -> None:
    backward, forward = S(0, 3, 0, 0), S(0, 2, 0, 5)
    result = SelectionSet.of([C(9, 0), backward, forward], primary=0)
    assert result.selections[0] == S(0, 5, 0, 0)


def test_of_rejects_empty_or_bad_primary() -> None:
    with pytest.raises(ValueError):
        SelectionSet.of([])
    with pytest.raises(ValueError):
        SelectionSet.of([C(0, 0)], primary=1)


_sel = st.builds(
    lambda a, b, c, d: S(a, b, c, d), *(st.integers(0, 3) for _ in range(4))
)


@given(st.lists(_sel, min_size=1, max_size=8), st.data())
def test_prop_of_output_satisfies_invariants(sels: list[Selection], data: st.DataObject) -> None:
    primary = data.draw(st.integers(0, len(sels) - 1))
    result = SelectionSet.of(sels, primary)
    SelectionSet(result.selections, result.primary)
    for s in sels:  # every input is covered by some output
        assert any(o.range.start <= s.range.start and s.range.end <= o.range.end for o in result.selections)


# --- cursor and map_through --------------------------------------------------


def test_cursor_factory() -> None:
    assert SelectionSet.cursor(P(1, 2)) == SelectionSet((C(1, 2),), 0)


def test_main_is_primary() -> None:
    assert SelectionSet((C(0, 0), C(1, 0)), 1).main == C(1, 0)


def test_map_through_maps_anchor_and_head() -> None:
    result = SelectionSet((S(0, 4, 0, 1),)).map_through([E(0, 0, 0, 0, "xx")])
    assert result.selections == (S(0, 6, 0, 3),)


def test_map_through_merges_collapsed_selections_and_keeps_primary() -> None:
    sels = SelectionSet((C(0, 1), C(0, 3)), primary=1)
    result = sels.map_through([E(0, 0, 0, 5, "")])
    assert result.selections == (C(0, 0),) and result.primary == 0
