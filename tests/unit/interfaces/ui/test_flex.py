"""Flex, Cells and Initial (ui/view.py): the sizes of a split's children."""

from __future__ import annotations

import math

import pytest

from kelpye.interfaces.ui.view import Cells, Flex, Initial


def test_flex_defaults_to_a_ratio_with_no_basis():
    assert Flex() == Flex(grow=1.0, shrink=1.0, basis=Cells(0))


def test_fixed_neither_grows_nor_shrinks():
    assert Flex.fixed(3) == Flex(grow=0.0, shrink=0.0, basis=Cells(3))


@pytest.mark.parametrize("field", ["grow", "shrink"])
@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, True, "1"])
def test_flex_rejects_a_grow_or_shrink_that_is_not_a_finite_number_at_least_0(field, bad):
    with pytest.raises(ValueError):
        Flex(**{field: bad})


def test_flex_rejects_a_basis_that_is_not_cells():
    with pytest.raises(ValueError):
        Flex(basis=3)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 1.5, True])
def test_cells_rejects_anything_but_an_int_at_least_0(bad):
    with pytest.raises(ValueError):
        Cells(bad)


def test_cells_allows_0():
    assert Cells(0).n == 0


@pytest.mark.parametrize("bad", [0, -3, 2.0, False])
def test_initial_rejects_anything_but_an_int_at_least_1(bad):
    with pytest.raises(ValueError):
        Initial(bad)
