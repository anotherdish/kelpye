"""Cell widths by grapheme cluster (ui/cells.py), shared by the core and Clients."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.textsafe import sanitize
from kelpye.interfaces.ui.cells import cell_width, graphemes, wrap


@pytest.mark.parametrize(
    ("text", "clusters"),
    [
        ("ab", [("a", 1), ("b", 1)]),
        ("中文", [("中", 2), ("文", 2)]),
        ("éx", [("é", 1), ("x", 1)]),  # a combining accent joins its base
        ("́", [("́", 1)]),  # a combining mark alone still takes a Cell
        ("❤️", [("❤️", 2)]),  # VS16 makes the heart an emoji
        ("\U0001f1ff\U0001f1fc", [("\U0001f1ff\U0001f1fc", 2)]),  # a flag
        ("\U0001f44d\U0001f3fd", [("\U0001f44d\U0001f3fd", 2)]),  # a skin tone
        ("각", [("각", 2)]),  # Hangul jamo
        ("\U0001f468‍\U0001f469", [("\U0001f468‍\U0001f469", 2)]),  # joined emoji
    ],
)
def test_each_cluster_takes_one_or_two_cells(text: str, clusters: list[tuple[str, int]]) -> None:
    assert list(graphemes(text)) == clusters


def test_a_devanagari_conjunct_is_one_cluster() -> None:
    [(cluster, width)] = graphemes("क्ष")
    assert cluster == "क्ष" and width in (1, 2)


def test_a_rendered_joiner_takes_its_eight_cells() -> None:
    assert cell_width(sanitize("‍")) == len("<U+200D>")


@given(st.text())
def test_cell_width_is_the_sum_of_cluster_widths(s: str) -> None:
    safe = sanitize(s)
    parts = list(graphemes(safe))
    assert "".join(c for c, _ in parts) == safe
    assert all(w in (1, 2) for _, w in parts)
    assert cell_width(safe) == sum(w for _, w in parts)


# --- wrapping -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "width", "indent", "rows"),
    [
        ("short", 10, "", ["short"]),
        ("", 10, "", [""]),
        ("one two three", 7, "", ["one two", "three"]),  # the space at the break is dropped
        ("abcdefghij", 4, "", ["abcd", "efgh", "ij"]),  # a long word breaks mid-word
        ("- one two three", 9, "  ", ["- one two", "  three"]),  # the indent counts against the width
        ("中文中文", 5, "", ["中文", "中文"]),  # a wide cluster never splits
    ],
)
def test_wrap_breaks_at_spaces_within_the_width(line: str, width: int, indent: str, rows: list[str]) -> None:
    assert wrap(line, width, indent) == rows


@given(st.text(alphabet="ab 中", max_size=40), st.integers(2, 12))
def test_wrapped_rows_fit_and_keep_every_non_space(line: str, width: int) -> None:
    rows = wrap(line, width)
    assert all(cell_width(r) <= width for r in rows)
    assert "".join(rows).replace(" ", "") == line.replace(" ", "")
