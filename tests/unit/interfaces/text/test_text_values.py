"""Position, Range and TextEdit (kelpye.interfaces.text.text)."""

import pytest

from kelpye.interfaces.text.text import Position, Range, TextEdit

P = Position


@pytest.mark.parametrize("line, col", [(-1, 0), (0, -1)])
def test_position_rejects_negative_line_or_col(line: int, col: int) -> None:
    with pytest.raises(ValueError):
        Position(line, col)


@pytest.mark.parametrize("line, col", [(1.0, 0), (0, 2.5), (True, 0), (0, False), ("1", 0)])
def test_position_rejects_non_int_and_bool(line: object, col: object) -> None:
    with pytest.raises(ValueError):
        Position(line, col)  # type: ignore[arg-type]


def test_position_orders_by_line_then_col() -> None:
    assert P(0, 5) < P(1, 0) < P(1, 1)


def test_range_rejects_start_after_end() -> None:
    with pytest.raises(ValueError):
        Range(P(1, 0), P(0, 3))


def test_range_empty_iff_start_equals_end() -> None:
    assert Range(P(2, 3), P(2, 3)).empty
    assert not Range(P(2, 3), P(2, 4)).empty


def test_range_is_hashable_value() -> None:
    assert Range(P(0, 0), P(0, 1)) == Range(P(0, 0), P(0, 1))
    assert len({Range(P(0, 0), P(0, 1)), Range(P(0, 0), P(0, 1))}) == 1


def test_textedit_insert_and_delete_shapes_are_valid() -> None:
    TextEdit(Range(P(0, 0), P(0, 0)), "x")
    TextEdit(Range(P(0, 0), P(0, 3)), "")


def test_textedit_allows_newlines_and_carriage_returns() -> None:
    TextEdit(Range(P(0, 0), P(0, 0)), "a\nb")
    TextEdit(Range(P(0, 0), P(0, 0)), "a\rb\r\n")


@pytest.mark.parametrize("text", ["\ud800", "a\udfffb"])
def test_textedit_rejects_lone_surrogates(text: str) -> None:
    with pytest.raises(ValueError):
        TextEdit(Range(P(0, 0), P(0, 0)), text)
