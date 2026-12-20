"""ScopeKind, ScopeRef and directory (kelpye.interfaces.config.scope)."""

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.config.scope import GLOBAL, Provenance, ScopeKind, ScopeRef, directory
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location


def test_kind_order_view_buffer_directory_buffer_type_activity_global() -> None:
    assert sorted(ScopeKind) == [
        ScopeKind.VIEW, ScopeKind.BUFFER, ScopeKind.DIRECTORY, ScopeKind.BUFFER_TYPE, ScopeKind.ACTIVITY,
        ScopeKind.GLOBAL,
    ]


def test_global_constant() -> None:
    assert GLOBAL == ScopeRef(ScopeKind.GLOBAL, "")


@pytest.mark.parametrize(
    "kind, key",
    [(ScopeKind.GLOBAL, "x"), (ScopeKind.VIEW, ""), (ScopeKind.BUFFER, ""), (ScopeKind.DIRECTORY, ""),
     (ScopeKind.BUFFER_TYPE, "")],
)
def test_scoperef_key_empty_iff_global(kind: ScopeKind, key: str) -> None:
    with pytest.raises(ValueError):
        ScopeRef(kind, key)


def test_directory_ref_key_is_location_uri() -> None:
    ref = directory(LOCAL, "/a/b")
    assert ref == ScopeRef(ScopeKind.DIRECTORY, Location(LOCAL, PurePosixPath("/a/b")).uri())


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
