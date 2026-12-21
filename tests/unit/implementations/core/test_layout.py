"""Laying a line out in rows (implementations/core/geometry.py ``layout_line``)."""

from __future__ import annotations

import pytest

from kelpye.implementations.core.geometry import LaidLine, Row, cell_of, layout_line
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import Wrap


def lay(text: str, wrap: Wrap = Wrap.WORD, width: int = 5, tab: int = 4,
        inline: tuple[tuple[int, int], ...] = ()) -> LaidLine:
    return layout_line(text, wrap, width, tab, inline)


def spans(laid: LaidLine) -> list[tuple[int, int]]:
    return [laid.span(r) for r in range(laid.rows)]


def test_off_is_one_row_scrolled_by_left_col() -> None:
    laid = lay("hello world", Wrap.OFF)
    assert spans(laid) == [(0, 11)]
    assert laid.x_of(7) == (0, 7) and laid.col_at(0, 7) == 7 and laid.col_at(0, 99) == 11
    assert laid.cells(0, 5, 3) == (3, 8)


def test_word_hangs_the_breaking_space_at_the_end_of_its_row() -> None:
    laid = lay("hello world")
    assert spans(laid) == [(0, 6), (6, 11)]
    assert laid.x_of(5) == (0, 5)  # the space, one cell past the edge
    assert laid.x_of(6) == (1, 0)
    assert laid.cells(0, 5, 0) == (0, 5)


def test_a_trailing_breaking_space_adds_no_row() -> None:
    laid = lay("abc ", width=3)
    assert spans(laid) == [(0, 4)] and laid.x_of(4) == (0, 4)


def test_a_word_longer_than_the_width_breaks_mid_word() -> None:
    assert spans(lay("abcdefgh ij", width=3)) == [(0, 3), (3, 6), (6, 9), (9, 11)]


def test_char_breaks_anywhere() -> None:
    assert spans(lay("hello world", Wrap.CHAR, width=4)) == [(0, 4), (4, 8), (8, 11)]


def test_a_wide_grapheme_is_never_split() -> None:
    laid = lay("a中b", Wrap.CHAR, width=2)
    assert spans(laid) == [(0, 1), (1, 2), (2, 3)]
    assert laid.x_of(1) == (1, 0)


def test_tab_stops_count_from_the_line_start_across_rows() -> None:
    laid = lay("abcdefg\tx", Wrap.CHAR, width=5, tab=4)
    assert spans(laid) == [(0, 5), (5, 9)]
    assert laid.x_of(8) == (1, 3)  # the tab at cell 7 reaches cell 8, not row-relative 4


def test_inline_virtual_text_is_unbreakable() -> None:
    laid = lay("ab cd", inline=((3, 4),))
    assert spans(laid) == [(0, 3), (3, 4), (4, 5)]
    assert laid.x_of(3) == (1, 4)  # the cursor is drawn after the Virtual Text
    assert laid.col_at(1, 2) == 3  # a cell of the Virtual Text: the column after it


def test_inline_virtual_text_inside_a_cluster_goes_before_it() -> None:
    laid = lay("e\u0301x", Wrap.OFF, inline=((1, 2),))
    assert laid.x_of(0) == laid.x_of(1) == (0, 2)
    assert laid.x_of(2) == (0, 3)


def test_a_last_row_wider_than_the_view_is_cut_at_its_width() -> None:
    laid = lay("abc", inline=((3, 9),))
    assert spans(laid) == [(0, 3), (3, 3)]
    assert laid.cells(1, 5, 0) == (3, 8)


@pytest.mark.parametrize("wrap", list(Wrap))
def test_an_empty_line_is_one_empty_row(wrap: Wrap) -> None:
    laid = lay("", wrap)
    assert spans(laid) == [(0, 0)] and laid.x_of(0) == (0, 0) and laid.col_at(0, 3) == 0


def test_width_one_and_less_give_a_cluster_a_row() -> None:
    assert spans(lay("ab", Wrap.CHAR, width=1)) == spans(lay("ab", Wrap.CHAR, width=0)) == [(0, 1), (1, 2)]


@pytest.mark.parametrize("wrap", list(Wrap))
def test_x_of_and_col_at_agree(wrap: Wrap) -> None:
    text = "héllo\twörld 中文 e\u0301 end"
    laid = lay(text, wrap, width=6, inline=((7, 2),))
    for col in range(len(text) + 1):
        if col < len(text) and text[col] == "\u0301":
            continue  # inside a cluster: drawn where it starts
        assert laid.col_at(*laid.x_of(col)) == col


def test_col_at_clamps_to_its_row() -> None:
    laid = lay("hello world")
    assert laid.col_at(0, 99) == 5  # a row's last column: its hanging space
    assert laid.col_at(1, 99) == 11  # the last row: the line's end
    assert laid.col_at(0, -3) == 0


def test_cell_of_finds_the_row_and_clamps_a_hanging_space() -> None:
    laid = lay("hello world")
    rows = [Row(0), Row(0, None, 1)]
    assert cell_of(rows, lambda _: laid, Position(0, 7), 5, 0) == (1, 1)
    assert cell_of(rows, lambda _: laid, Position(0, 5), 5, 0) == (0, 4)
    assert cell_of(rows[1:], lambda _: laid, Position(0, 2), 5, 0) is None


def test_cell_of_unwrapped_is_none_outside_the_width() -> None:
    laid = lay("hello world", Wrap.OFF)
    assert cell_of([Row(0)], lambda _: laid, Position(0, 7), 5, 3) == (0, 4)
    assert cell_of([Row(0)], lambda _: laid, Position(0, 9), 5, 3) is None
