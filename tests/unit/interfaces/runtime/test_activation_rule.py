"""ActivationRule construction and ``files`` (kelpye.interfaces.runtime.extension)."""

from dataclasses import dataclass
from pathlib import PurePosixPath as PP
from typing import Any

import pytest

from kelpye.interfaces.config.scope import BufferScope, DirectoryScope, GlobalScope, ViewScope
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.extension import ActivationRule, Extension
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.text.buffer_type import SPECIAL, TEXT, BufferType


class Py(Extension):
    name = "py"
    Config = type("Config", (), {})

    def attach(self, at: Any, target: Any) -> None: ...


@dataclass
class FakeBuffer:
    location: Location | None


def buf(path: str | None) -> Any:
    return FakeBuffer(Location(LOCAL, PP(path)) if path else None)


@pytest.mark.parametrize("kind", [DirectoryScope, BufferType, Activity, GlobalScope])
def test_rejects_targets_other_than_views_and_buffers(kind: Any) -> None:
    with pytest.raises(ValueError):
        ActivationRule("r", Py, kind, lambda t: True)


@pytest.mark.parametrize("kind", [ViewScope, BufferScope])
def test_accepts_view_and_buffer(kind: Any) -> None:
    assert ActivationRule("r", Py, kind, lambda t: True).scope is kind


def test_files_scope_is_buffer_and_fields_passed() -> None:
    rule = ActivationRule.files("python", Py, "*.py")
    assert (rule.name, rule.extension, rule.scope) == ("python", Py, BufferScope)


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


PYTHON = BufferType("python", "Python", parent=TEXT)
DJANGO = BufferType("django", "Django", parent=PYTHON)


@dataclass
class TypedBuffer:
    type: BufferType


def test_types_scope_is_buffer() -> None:
    assert ActivationRule.types("lsp", Py, PYTHON).scope == BufferScope


def test_types_matches_the_type_and_its_descendants() -> None:
    rule = ActivationRule.types("lsp", Py, PYTHON)
    assert rule.when(TypedBuffer(PYTHON)) and rule.when(TypedBuffer(DJANGO))
    assert not rule.when(TypedBuffer(TEXT)) and not rule.when(TypedBuffer(SPECIAL))


def test_types_matches_any_of_several() -> None:
    rule = ActivationRule.types("r", Py, PYTHON, SPECIAL)
    assert rule.when(TypedBuffer(SPECIAL)) and rule.when(TypedBuffer(DJANGO))


def test_types_rejects_no_types() -> None:
    with pytest.raises(ValueError):
        ActivationRule.types("r", Py)
