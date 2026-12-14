"""ScopeKind and ScopeRef (kelpye.interfaces.config.scope)."""

import pytest

from kelpye.interfaces.config.scope import DEFAULT, USER, ScopeKind, ScopeRef


def test_kind_order_most_specific_lowest() -> None:
    order = [ScopeKind.VIEW, ScopeKind.BUFFER, ScopeKind.WORKSPACE, ScopeKind.HOST, ScopeKind.TYPE, ScopeKind.USER,
             ScopeKind.DEFAULT]
    assert sorted(ScopeKind) == order


def test_user_default_constants() -> None:
    assert USER == ScopeRef(ScopeKind.USER, "") and DEFAULT == ScopeRef(ScopeKind.DEFAULT, "")


@pytest.mark.parametrize(
    "kind, key",
    [(ScopeKind.USER, "x"), (ScopeKind.DEFAULT, "x"), (ScopeKind.VIEW, ""), (ScopeKind.BUFFER, ""),
     (ScopeKind.WORKSPACE, ""), (ScopeKind.HOST, ""), (ScopeKind.TYPE, "")],
)
def test_scoperef_key_empty_iff_user_or_default(kind: ScopeKind, key: str) -> None:
    with pytest.raises(ValueError):
        ScopeRef(kind, key)
