"""The contract of ``Text`` (kelpye.interfaces.text.text). Subclass it with a
``make_text`` factory for each implementation; TextStorage and its snapshots
both satisfy it.
"""

from abc import ABC, abstractmethod

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from kelpye.interfaces.text.text import Position, Range, Text

P = Position
CONTRACT = settings(suppress_health_check=[HealthCheck.differing_executors])
TEXT = st.text(st.sampled_from("ab\n\r 😀"), max_size=20)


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
