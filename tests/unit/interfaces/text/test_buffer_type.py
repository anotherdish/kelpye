"""BufferType values (kelpye.interfaces.text.buffer_type)."""

import pytest

from kelpye.interfaces.text.buffer_type import (
    CONSOLE,
    CORE_TYPES,
    HARNESS,
    MAX_TYPE_DEPTH,
    MAX_TYPE_LABEL,
    MAX_TYPE_NAME,
    PROMPT,
    SPECIAL,
    TERMINAL,
    TEXT,
    BufferType,
)

PYTHON = BufferType("python", "Python", parent=TEXT)
REPL = BufferType("repl", "IPython", parent=SPECIAL)


@pytest.mark.parametrize("name", ["", "Python", "py_thon", "-py", "py-", "py--x", "a b", "x" * (MAX_TYPE_NAME + 1)])
def test_rejects_invalid_names(name: str) -> None:
    with pytest.raises(ValueError):
        BufferType(name, "Label")


@pytest.mark.parametrize("name", ["python", "c99", "file-sync-review", "x" * MAX_TYPE_NAME])
def test_accepts_valid_names(name: str) -> None:
    assert BufferType(name, "Label").name == name


@pytest.mark.parametrize("label", ["", "a\nb", "x" * (MAX_TYPE_LABEL + 1)])
def test_rejects_invalid_labels(label: str) -> None:
    with pytest.raises(ValueError):
        BufferType("t", label)


def test_lineage_is_the_type_then_its_ancestors() -> None:
    child = BufferType("django", "Django", parent=PYTHON)
    assert child.lineage == (child, PYTHON, TEXT)
    assert TEXT.lineage == (TEXT,)


def test_is_a_covers_itself_and_ancestors_only() -> None:
    child = BufferType("django", "Django", parent=PYTHON)
    assert child.is_a(child) and child.is_a(PYTHON) and child.is_a(TEXT)
    assert not PYTHON.is_a(child) and not child.is_a(SPECIAL)


def test_lineage_depth_is_bounded() -> None:
    t = TEXT
    for i in range(MAX_TYPE_DEPTH - 1):
        t = BufferType(f"t{i}", "T", parent=t)
    with pytest.raises(ValueError):
        BufferType("too-deep", "T", parent=t)


def test_a_lineage_cannot_name_one_type_twice() -> None:
    with pytest.raises(ValueError):
        BufferType("text", "Again", parent=TEXT)


def test_a_type_is_its_name() -> None:
    """A Reload's fresh value, with a fixed label or doc, is the same type."""
    again = BufferType("python", "Python 3", parent=TEXT, doc="changed")
    assert again == PYTHON and hash(again) == hash(PYTHON)
    assert {PYTHON: 1}[again] == 1
    assert BufferType("ruby", "Python", parent=TEXT) != PYTHON


def test_owned_types_descend_from_special_or_prompt() -> None:
    assert REPL.owned and SPECIAL.owned and PROMPT.owned
    assert BufferType("history", "History", parent=PROMPT).owned
    assert not TEXT.owned and not PYTHON.owned


def test_the_core_types_are_three_roots_and_the_consoles_under_special() -> None:
    assert CORE_TYPES == (TEXT, SPECIAL, PROMPT, CONSOLE, TERMINAL, HARNESS)
    assert CONSOLE.parent == SPECIAL and TERMINAL.parent == CONSOLE and HARNESS.parent == TERMINAL
    assert [t for t in CORE_TYPES if t.parent is None] == [TEXT, SPECIAL, PROMPT]
