"""ActivationRule construction and ``files`` (pye.interfaces.runtime.extension)."""

from dataclasses import dataclass
from pathlib import PurePosixPath as PP
from typing import Any

import pytest

from pye.interfaces.config.scope import ScopeKind
from pye.interfaces.hosts.location import LOCAL, Location
from pye.interfaces.runtime.extension import ActivationRule, Extension


class Py(Extension):
    name = "py"
    Config = type("Config", (), {})

    def attach(self, at: Any, target: Any) -> None: ...


@dataclass
class FakeBuffer:
    location: Location | None


def buf(path: str | None) -> Any:
    return FakeBuffer(Location(LOCAL, PP(path)) if path else None)


@pytest.mark.parametrize("kind", [ScopeKind.USER, ScopeKind.DEFAULT])
def test_rejects_user_and_default_scope(kind: ScopeKind) -> None:
    with pytest.raises(ValueError):
        ActivationRule("r", Py, kind, lambda t: True)


@pytest.mark.parametrize("kind", [ScopeKind.VIEW, ScopeKind.BUFFER, ScopeKind.WORKSPACE, ScopeKind.HOST])
def test_accepts_view_buffer_workspace_host(kind: ScopeKind) -> None:
    assert ActivationRule("r", Py, kind, lambda t: True).scope == kind


def test_files_scope_is_buffer_and_fields_passed() -> None:
    rule = ActivationRule.files("python", Py, "*.py")
    assert (rule.name, rule.extension, rule.scope) == ("python", Py, ScopeKind.BUFFER)


def test_files_matches_file_name_any_glob() -> None:
    rule = ActivationRule.files("python", Py, "*.py", "*.pyi")
    assert rule.when(buf("/a/b.py")) and rule.when(buf("/a/b.pyi"))
    assert not rule.when(buf("/a/b.txt"))


def test_files_case_sensitive() -> None:
    assert not ActivationRule.files("python", Py, "*.py").when(buf("/a/B.PY"))


def test_files_matches_name_not_directory() -> None:
    assert not ActivationRule.files("python", Py, "*.py").when(buf("/x.py/foo"))


def test_files_false_without_location() -> None:
    assert not ActivationRule.files("python", Py, "*").when(buf(None))


@pytest.mark.parametrize("globs", [(), ("src/*.py",)])
def test_files_rejects_no_globs_or_slash(globs: tuple[str, ...]) -> None:
    with pytest.raises(ValueError):
        ActivationRule.files("python", Py, *globs)
