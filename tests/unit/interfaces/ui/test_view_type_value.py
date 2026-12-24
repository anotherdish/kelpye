"""The ViewType value (kelpye.interfaces.ui.view_type)."""

import pytest

from kelpye.interfaces.ui.view_type import (
    INPUT,
    LIVE_INPUT,
    MAX_VIEW_TYPE_DEPTH,
    MAX_VIEW_TYPE_LABEL,
    MAX_VIEW_TYPE_NAME,
    ViewType,
)

MODAL = ViewType("modal", parent=INPUT)
NORMAL = ViewType("normal", "NORMAL", parent=MODAL)


def test_a_type_is_its_name() -> None:
    assert NORMAL == ViewType("normal", "other", doc="x") and hash(NORMAL) == hash(ViewType("normal"))
    assert NORMAL != MODAL


def test_lineage_and_family() -> None:
    assert NORMAL.lineage == (NORMAL, MODAL, INPUT)
    assert NORMAL.family == LIVE_INPUT.family == INPUT == INPUT.family
    assert NORMAL.is_a(NORMAL) and NORMAL.is_a(MODAL) and not MODAL.is_a(NORMAL)


@pytest.mark.parametrize("name", ["", "A", "a b", "-a", "a--b", "x" * (MAX_VIEW_TYPE_NAME + 1)])
def test_rejects_invalid_names(name: str) -> None:
    with pytest.raises(ValueError):
        ViewType(name)


@pytest.mark.parametrize("label", ["a\nb", "x" * (MAX_VIEW_TYPE_LABEL + 1)])
def test_rejects_invalid_labels(label: str) -> None:
    with pytest.raises(ValueError):
        ViewType("t", label)


def test_rejects_a_cycle_and_a_lineage_too_deep() -> None:
    with pytest.raises(ValueError):
        ViewType("modal", parent=NORMAL)
    t = ViewType("t0")
    for i in range(1, MAX_VIEW_TYPE_DEPTH):
        t = ViewType(f"t{i}", parent=t)
    with pytest.raises(ValueError):
        ViewType("last", parent=t)
