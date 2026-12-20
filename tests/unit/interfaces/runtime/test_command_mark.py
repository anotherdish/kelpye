"""``@command`` and ``mark_of`` (kelpye.interfaces.runtime.command)."""

import pytest

from kelpye.interfaces.runtime.agent_permissions import MAX_CONSEQUENCE
from kelpye.interfaces.runtime.command import CommandMark, command, mark_of


def test_name_defaults_to_dashed_fn_name() -> None:
    @command()
    def file_open() -> None: ...

    assert mark_of(file_open) == CommandMark("file-open", "")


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


# --- consequence (Agent Permissions) -------------------------------------------------------


def test_consequence_is_recorded_on_the_mark() -> None:
    @command("t-delete", consequence="delete the file at the path given")
    def f() -> None: ...

    mark = mark_of(f)
    assert mark is not None and mark.consequence == "delete the file at the path given"


def test_consequence_defaults_to_none() -> None:
    @command()
    def find_file() -> None:
        """Find a file."""

    mark = mark_of(find_file)
    assert mark is not None and mark.consequence is None


def test_a_consequence_of_max_consequence_characters_is_accepted() -> None:
    @command("t-max", consequence="c" * MAX_CONSEQUENCE)
    def f() -> None: ...

    mark = mark_of(f)
    assert mark is not None and mark.consequence == "c" * MAX_CONSEQUENCE


@pytest.mark.parametrize(
    "consequence",
    ["c" * (MAX_CONSEQUENCE + 1), "two\nlines", "a\x1b[31m colour", "bell\x07"],
    ids=["too long", "newline", "escape", "bell"],
)
def test_rejects_a_long_consequence_or_one_with_control_characters(consequence: str) -> None:
    with pytest.raises(ValueError):
        command("t-bad", consequence=consequence)


def test_applies_to_defaults_to_no_types() -> None:
    @command()
    def f() -> None: ...

    mark = mark_of(f)
    assert mark is not None and mark.applies_to == ()


def test_applies_to_one_type_or_a_sequence_is_kept_as_a_tuple() -> None:
    from kelpye.interfaces.text.buffer_type import PROMPT, TEXT

    @command(applies_to=TEXT)
    def one() -> None: ...

    @command(applies_to=[TEXT, PROMPT])
    def two() -> None: ...

    assert mark_of(one).applies_to == (TEXT,)  # type: ignore[union-attr]
    assert mark_of(two).applies_to == (TEXT, PROMPT)  # type: ignore[union-attr]


@pytest.mark.parametrize("bad", ["text", ["text"], 3, [None]])
def test_applies_to_anything_but_buffer_types_raises_type_error(bad: object) -> None:
    with pytest.raises(TypeError):
        command(applies_to=bad)  # type: ignore[arg-type]


def test_jump_is_recorded_on_the_mark() -> None:
    @command()
    def stay() -> None: ...

    @command(jump=True)
    def go() -> None: ...

    assert mark_of(stay).jump is False  # type: ignore[union-attr]
    assert mark_of(go).jump is True  # type: ignore[union-attr]


def test_internal_is_marked_and_its_name_has_a_double_dash() -> None:
    @command("x--click", internal=True)
    def click() -> None: ...

    @command(internal=True)
    def x__drag() -> None: ...

    assert mark_of(click).internal is True  # type: ignore[union-attr]
    assert mark_of(x__drag).name == "x--drag"  # type: ignore[union-attr]


@pytest.mark.parametrize(("name", "internal"), [("x--click", False), ("x-click", True)])
def test_internal_and_a_double_dash_must_agree(name: str, internal: bool) -> None:
    with pytest.raises(ValueError, match="internal"):
        @command(name, internal=internal)
        def f() -> None: ...
