"""The contract of ``Text`` (kelpye.interfaces.text.text). Subclass it with a
``make_text`` factory for each implementation; TextStorage and its snapshots
both satisfy it.
"""

from abc import ABC, abstractmethod

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kelpye.interfaces.text.text import Position, PositionEncoding, Range, Text, TextEdit

P = Position
CONTRACT = settings(suppress_health_check=[HealthCheck.differing_executors])
TEXT = st.text(st.sampled_from("ab\n\r 😀"), max_size=20)
# é, € and 😀 take 2, 3 and 4 UTF-8 bytes; 😀 is a UTF-16 surrogate pair.
WIDE_TEXT = st.text(st.sampled_from("ab\n\ré€😀"), max_size=20)
UTF8, UTF16, UTF32 = PositionEncoding.UTF8, PositionEncoding.UTF16, PositionEncoding.UTF32


def units_of(line: str, col: int, encoding: PositionEncoding) -> int:
    """A test-owned oracle: ``col`` of ``line`` in ``encoding``'s code units."""
    prefix = line[:col]
    match encoding:
        case PositionEncoding.UTF8:
            return len(prefix.encode("utf-8"))
        case PositionEncoding.UTF16:
            return len(prefix.encode("utf-16-le")) // 2
        case PositionEncoding.UTF32:
            return len(prefix)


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


class TextContract(ABC):
    @abstractmethod
    def make_text(self, s: str) -> Text: ...

    def test_empty_text_has_one_empty_line(self) -> None:
        t = self.make_text("")
        assert t.line_count == 1 and t.line(0) == "" and str(t) == ""

    def test_trailing_newline_gives_empty_last_line(self) -> None:
        t = self.make_text("a\n")
        assert t.line_count == 2 and t.line(1) == ""

    def test_only_lf_breaks_lines(self) -> None:
        t = self.make_text("a b\u0085c\rd\ne")
        assert t.line_count == 2 and t.line(0) == "a b\u0085c\rd"

    def test_line_excludes_newline(self) -> None:
        assert self.make_text("ab\ncd").line(0) == "ab"

    @pytest.mark.parametrize("index", [-1, 2])
    def test_line_out_of_range_and_negative_raise_indexerror(self, index: int) -> None:
        with pytest.raises(IndexError):
            self.make_text("a\nb").line(index)

    def test_lines_clamps_and_empty_when_start_ge_stop(self) -> None:
        t = self.make_text("a\nb\nc")
        assert list(t.lines(1, 99)) == ["b", "c"]
        assert list(t.lines(-5, 1)) == ["a"]
        assert list(t.lines(2, 2)) == [] and list(t.lines(3, 1)) == []

    def test_str_joins_with_lf(self) -> None:
        assert str(self.make_text("a\nb\n")) == "a\nb\n"

    def test_slice_single_and_multiline(self) -> None:
        t = self.make_text("abc\ndef")
        assert t.slice(Range(P(0, 1), P(0, 3))) == "bc"
        assert t.slice(Range(P(0, 2), P(1, 1))) == "c\nd"
        assert t.slice(Range(P(1, 3), P(1, 3))) == ""

    @pytest.mark.parametrize("end", [P(0, 4), P(2, 0)])
    def test_slice_invalid_raises_valueerror(self, end: Position) -> None:
        with pytest.raises(ValueError):
            self.make_text("abc\ndef").slice(Range(P(0, 0), end))

    def test_cols_count_code_points_astral(self) -> None:
        t = self.make_text("😀x")
        assert t.slice(Range(P(0, 1), P(0, 2))) == "x"
        assert t.offset_of(P(0, 2)) == 2

    def test_offset_of_end_of_line_and_end_of_text(self) -> None:
        t = self.make_text("ab\ncd")
        assert t.offset_of(P(0, 2)) == 2 and t.offset_of(P(1, 0)) == 3 and t.offset_of(P(1, 2)) == 5

    @pytest.mark.parametrize("pos", [P(0, 3), P(2, 0)])
    def test_offset_of_invalid_position_raises(self, pos: Position) -> None:
        with pytest.raises(ValueError):
            self.make_text("ab\ncd").offset_of(pos)

    def test_position_at_newline_offset_is_eol(self) -> None:
        assert self.make_text("ab\ncd").position_at(2) == P(0, 2)

    @pytest.mark.parametrize("offset", [-1, 6])
    def test_position_at_out_of_range_raises(self, offset: int) -> None:
        with pytest.raises(ValueError):
            self.make_text("ab\ncd").position_at(offset)

    def test_clamp_line_then_col(self) -> None:
        t = self.make_text("abc\nde")
        assert t.clamp(P(99, 0)) == P(1, 0)
        assert t.clamp(P(99, 99)) == P(1, 2)
        assert t.clamp(P(0, 99)) == P(0, 3)

    def test_clamp_of_a_huge_position_is_the_end_of_the_text(self) -> None:
        """Past any fixed-width int (a native implementation's u32), still clamped."""
        assert self.make_text("abc\nde").clamp(P(2**40, 2**40)) == P(1, 2)

    @pytest.mark.parametrize("pos", [P(2**40, 0), P(0, 2**40)])
    def test_offset_of_a_huge_position_raises_valueerror(self, pos: Position) -> None:
        with pytest.raises(ValueError):
            self.make_text("ab").offset_of(pos)

    def test_slice_to_a_huge_position_raises_valueerror(self) -> None:
        with pytest.raises(ValueError):
            self.make_text("ab").slice(Range(P(0, 0), P(2**40, 0)))

    @CONTRACT
    @given(TEXT)
    def test_prop_offset_position_inverse(self, s: str) -> None:
        t = self.make_text(s)
        for offset in range(len(s) + 1):
            assert t.offset_of(t.position_at(offset)) == offset
        for line in range(t.line_count):
            for col in range(len(t.line(line)) + 1):
                assert t.position_at(t.offset_of(P(line, col))) == P(line, col)

    @CONTRACT
    @given(TEXT)
    def test_prop_line_count_matches_lf_count(self, s: str) -> None:
        t = self.make_text(s)
        assert t.line_count == s.count("\n") + 1 and str(t) == s

    @pytest.mark.parametrize("encoding, units", [(UTF8, 4), (UTF16, 2), (UTF32, 1)])
    def test_to_units_counts_8_16_32(self, encoding: PositionEncoding, units: int) -> None:
        t = self.make_text("x\n😀y")
        assert t.to_units([P(1, 1), P(1, 2), P(0, 0)], encoding) == [(1, units), (1, units + 1), (0, 0)]

    @CONTRACT
    @given(WIDE_TEXT, st.sampled_from(PositionEncoding))
    def test_units_roundtrip(self, s: str, encoding: PositionEncoding) -> None:
        t = self.make_text(s)
        positions = [P(line, col) for line in range(t.line_count) for col in range(len(t.line(line)) + 1)]
        units = t.to_units(positions, encoding)
        assert units == [(p.line, units_of(t.line(p.line), p.col, encoding)) for p in positions]
        assert t.from_units(units, encoding) == positions

    def test_from_units_rounds_down_in_code_point(self) -> None:
        t = self.make_text("a😀b")
        assert t.from_units([(0, 2), (0, 3), (0, 4), (0, 5)], UTF8) == [P(0, 1), P(0, 1), P(0, 1), P(0, 2)]
        assert t.from_units([(0, 2), (0, 3)], UTF16) == [P(0, 1), P(0, 2)]

    @pytest.mark.parametrize("encoding", list(PositionEncoding))
    def test_from_units_col_past_end_clamps(self, encoding: PositionEncoding) -> None:
        assert self.make_text("ab\ncd").from_units([(0, 9), (1, 2**31)], encoding) == [P(0, 2), P(1, 2)]

    @pytest.mark.parametrize("encoding", list(PositionEncoding))
    def test_from_units_line_past_end_is_text_end(self, encoding: PositionEncoding) -> None:
        assert self.make_text("ab\ncd😀").from_units([(2, 0), (9, 9)], encoding) == [P(1, 3), P(1, 3)]

    @pytest.mark.parametrize("encoding", list(PositionEncoding))
    def test_units_invalid_raise(self, encoding: PositionEncoding) -> None:
        t = self.make_text("ab\ncd")
        for pos in (P(0, 3), P(2, 0), P(2**40, 0)):
            with pytest.raises(ValueError):
                t.to_units([P(0, 0), pos], encoding)
        for units in ((-1, 0), (0, -1), (2**32, 0), (0, 2**32)):
            with pytest.raises(ValueError):
                t.from_units([(0, 0), units], encoding)

    @CONTRACT
    @given(batches())
    def test_applied_equals_apply_and_keeps_original(self, batch: tuple[str, list[tuple[int, int, str]]]) -> None:
        s, edits = batch
        t = self.make_text(s)
        after = t.applied(to_batch(s, edits))
        assert str(after) == apply_flat(s, edits) and after.line_count == str(after).count("\n") + 1
        assert str(t) == s

    @pytest.mark.parametrize(
        "batch",
        [(E(0, 0, 0, 3, "X"), E(0, 2, 0, 4, "Y")), (E(0, 0, 0, 0, "ok"), E(0, 9, 0, 9, "x")), (E(0, 0, 2**40, 0, ""),)],
    )
    def test_applied_invalid_batch_raises(self, batch: tuple[TextEdit, ...]) -> None:
        t = self.make_text("abcd\nx")
        with pytest.raises(ValueError):
            t.applied(batch)
        assert str(t) == "abcd\nx"
