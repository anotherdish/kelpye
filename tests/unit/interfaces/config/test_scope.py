"""The scope classes and directory (kelpye.interfaces.config.scope)."""

import copy
import pickle
from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.config.scope import (
    GLOBAL,
    AllOf,
    AnyOf,
    BufferScope,
    DirectoryScope,
    GlobalScope,
    Provenance,
    Scope,
    ViewScope,
    directory,
)
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.view import ViewId
from kelpye.interfaces.ui.view_type import ViewType

TEXT = BufferType("text", "Text")
PYTHON = BufferType("python", "Python", parent=TEXT)
GO = BufferType("go", "Go", parent=TEXT)
MODAL = ViewType("modal")
NORMAL = ViewType("normal", parent=MODAL)
INSERT = ViewType("insert", parent=MODAL)
SHOWING = ViewType("showing")
WALK = Activity("walk", "Walk")
V = ViewScope(ViewId("v1"))

EVERY_KIND: list[Scope] = [
    ViewScope(ViewId("x")), BufferScope(BufferId("x")), directory(LOCAL, "/x"), BufferType("x", "X"),
    Activity("x", "X"), ViewType("x"), GLOBAL,
]


def test_scopes_of_different_kinds_never_equal() -> None:
    """Even with the same id or name: they are keys of one table."""
    assert len(set(EVERY_KIND)) == len(EVERY_KIND)


def test_equal_values_are_the_same_scope() -> None:
    assert ViewScope(ViewId("1")) == ViewScope(ViewId("1")) != ViewScope(ViewId("2"))
    assert GlobalScope() == GLOBAL and hash(GlobalScope()) == hash(GLOBAL)


def test_a_buffer_type_or_activity_scope_is_its_name() -> None:
    """The value a Reload imports is the Scope the old one was."""
    assert BufferType("x", "Old") == BufferType("x", "New", parent=BufferType("y", "Y"))
    assert Activity("x", "Old") == Activity("x", "New", doc="changed")


def test_no_other_class_is_a_scope() -> None:
    with pytest.raises(TypeError):
        class Mine(Scope):
            pass
    with pytest.raises(TypeError):
        class ViewScope(Scope):  # a sealed name, defined elsewhere
            pass


@pytest.mark.parametrize("scope", EVERY_KIND, ids=lambda s: type(s).__name__)
def test_a_scope_is_frozen_and_copies_equal(scope: Scope) -> None:
    with pytest.raises((AttributeError, TypeError)):
        scope.extra = 1  # type: ignore[attr-defined]
    assert copy.copy(scope) == scope and pickle.loads(pickle.dumps(scope)) == scope


@pytest.mark.parametrize(
    ("scope", "kind", "key", "shown"),
    [
        (ViewScope(ViewId("v1")), "view", "v1", "view scope"),
        (BufferScope(BufferId("b1")), "buffer", "b1", "buffer scope"),
        (directory(HostId("dev"), "/a b"), "directory", "ssh://dev/a%20b", "directory ssh://dev/a%20b"),
        (BufferType("python", "Python"), "buffer_type", "python", "python type"),
        (Activity("walk", "Walk"), "activity", "walk", "activity walk"),
        (NORMAL, "view_type", "normal", "normal view"),
        (GLOBAL, "global", "", "global scope"),
        (NORMAL & PYTHON, "all", "buffer_type:python & view_type:normal", "python type & normal view"),
    ],
)
def test_how_a_scope_is_shown(scope: Scope, kind: str, key: str, shown: str) -> None:
    assert (scope.kind, scope.key, str(scope)) == (kind, key, shown)


# --- & and | ------------------------------------------------------------------------


def test_and_is_the_same_scope_in_any_order() -> None:
    a = PYTHON & NORMAL & V
    assert a == V & (NORMAL & PYTHON) == NORMAL & V & PYTHON and hash(a) == hash(V & NORMAL & PYTHON)
    assert isinstance(a, AllOf) and a.members == (V, PYTHON, NORMAL)  # narrowest kind first


def test_and_drops_repeats_and_global() -> None:
    assert PYTHON & PYTHON == PYTHON and PYTHON & NORMAL & NORMAL == PYTHON & NORMAL
    assert GLOBAL & NORMAL == NORMAL & GLOBAL == NORMAL and GLOBAL & GLOBAL == GLOBAL


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (PYTHON, GO), (NORMAL, INSERT), (V, ViewScope(ViewId("v2"))), (directory(LOCAL, "/a"), directory(LOCAL, "/b")),
        (WALK, Activity("other", "Other")),
        (PYTHON, TEXT), (NORMAL, MODAL),  # one implies the other
        (PYTHON & NORMAL, INSERT), (PYTHON, NORMAL & GO),
    ],
)
def test_and_refuses_two_of_one_axis(a: Scope, b: Scope) -> None:
    with pytest.raises(ValueError):
        a & b
    with pytest.raises(ValueError):
        b & a


def test_and_takes_view_types_of_different_families() -> None:
    assert (NORMAL & SHOWING).members == (NORMAL, SHOWING) == (SHOWING & NORMAL).members


def test_or_holds_each_alternative_once() -> None:
    assert (NORMAL | INSERT | NORMAL) == AnyOf((NORMAL, INSERT))
    assert NORMAL | NORMAL == NORMAL


def test_and_spreads_over_or_and_binds_tighter() -> None:
    each = AnyOf((PYTHON & NORMAL, PYTHON & INSERT))
    assert PYTHON & (NORMAL | INSERT) == (NORMAL | INSERT) & PYTHON == each
    assert (PYTHON | GO) & (NORMAL | INSERT) == AnyOf((PYTHON & NORMAL, PYTHON & INSERT, GO & NORMAL, GO & INSERT))
    assert PYTHON & NORMAL | GO == AnyOf((PYTHON & NORMAL, GO))


def test_and_over_or_refuses_all_if_one_alternative_is_impossible() -> None:
    with pytest.raises(ValueError):
        (PYTHON | NORMAL) & INSERT


def test_an_or_is_not_a_scope() -> None:
    assert not isinstance(NORMAL | INSERT, Scope)


def test_operators_refuse_anything_else() -> None:
    for bad in ("normal", None, 1):
        with pytest.raises(TypeError):
            NORMAL & bad  # type: ignore[operator]
        with pytest.raises(TypeError):
            (NORMAL | INSERT) | bad  # type: ignore[operator]


def test_directory_scope_holds_its_location() -> None:
    assert directory(LOCAL, "/a/b") == DirectoryScope(Location(LOCAL, PurePosixPath("/a/b")))


def test_directory_defaults_to_host_root() -> None:
    host = HostId("devbox")
    assert directory(host) == directory(host, "/")
    assert directory(host) != directory(LOCAL)


@pytest.mark.parametrize("path", ["a/b", "/a/../b", "//a"])
def test_directory_rejects_relative_or_unnormalized_path(path: str) -> None:
    with pytest.raises(ValueError):
        directory(LOCAL, path)


def test_default_provenance_has_no_scope() -> None:
    assert Provenance("plugin", None).scope is None
