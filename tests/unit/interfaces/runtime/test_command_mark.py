"""``@command`` and ``mark_of`` (pye.interfaces.runtime.command)."""

import pytest

from pye.interfaces.runtime.command import CommandMark, command, mark_of


def test_name_defaults_to_dashed_fn_name() -> None:
    @command()
    def find_file() -> None: ...

    assert mark_of(find_file) == CommandMark("find-file", "")


def test_explicit_name_and_doc() -> None:
    @command("open.thing", doc="Open it.")
    def f() -> None:
        """Ignored."""

    assert mark_of(f) == CommandMark("open.thing", "Open it.")


def test_doc_defaults_to_cleaned_docstring() -> None:
    @command()
    def g() -> None:
        """First line.

            Indented.
        """

    mark = mark_of(g)
    assert mark is not None and mark.doc == "First line.\n\nIndented."


def test_returns_same_callable() -> None:
    def h() -> None: ...

    assert command()(h) is h


def test_unmarked_is_none() -> None:
    def h() -> None: ...

    assert mark_of(h) is None


@pytest.mark.parametrize("name", ["_x", "Find", "a b", ""])
def test_rejects_invalid_explicit_name(name: str) -> None:
    def h() -> None: ...

    with pytest.raises(ValueError):
        command(name)(h)


def test_rejects_invalid_derived_name() -> None:
    def _private() -> None: ...

    with pytest.raises(ValueError):
        command()(_private)
    with pytest.raises(ValueError):
        command()(lambda: None)


def test_bare_decorator_rejected() -> None:
    def h() -> None: ...

    with pytest.raises(TypeError):
        command(h)  # type: ignore[arg-type]
