"""``@command`` (kelpye.interfaces.runtime.command)."""

from typing import Annotated

import pytest

from kelpye.interfaces.runtime.agent_permissions import MAX_CONSEQUENCE
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.declaration import CommandMark


def test_name_defaults_to_dashed_fn_name() -> None:
    @command()
    def file_open() -> None: ...

    assert file_open.mark == CommandMark("file-open", "")


def test_explicit_name_and_doc() -> None:
    @command("open.thing", doc="Open it.")
    def f() -> None:
        """Ignored."""

    assert f.mark == CommandMark("open.thing", "Open it.")


def test_doc_defaults_to_cleaned_docstring() -> None:
    @command()
    def g() -> None:
        """First line.

            Indented.
        """

    mark = g.mark
    assert mark is not None and mark.doc == "First line.\n\nIndented."


def test_calling_it_calls_the_function() -> None:
    @command()
    def add(a: int, b: int = 1) -> int:
        return a + b

    assert (add(1), add(1, b=2)) == (2, 3)


def test_as_a_method_it_is_the_bound_methods_command() -> None:
    class Greeter:
        @command("t-greet")
        def greet(self, name: str) -> str:
            return f"{self}{name}"

        def __str__(self) -> str:
            return "hi "

    greet = Greeter().greet
    assert greet.name == "t-greet" and greet("bo") == "hi bo"
    assert dict(greet.with_args(name="bo").args) == {"name": "bo"}


def test_with_args_takes_what_a_caller_gives_not_what_a_run_fills() -> None:
    @command("t-open")
    def t_open(ctx: CommandContext, path: Annotated[str, Ask("Path: ")], line: int = 1) -> None: ...

    @command("t-goto")
    def t_goto(line: int) -> None: ...

    assert t_open.with_args(line=3).args == (("line", 3),)
    for wrong in (lambda: t_open.with_args(ctx=None), lambda: t_open.with_args(line="3"), lambda: t_goto.with_args()):
        with pytest.raises(TypeError):
            wrong()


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

    mark = f.mark
    assert mark is not None and mark.consequence == "delete the file at the path given"


def test_consequence_defaults_to_none() -> None:
    @command()
    def find_file() -> None:
        """Find a file."""

    mark = find_file.mark
    assert mark is not None and mark.consequence is None


def test_a_consequence_of_max_consequence_characters_is_accepted() -> None:
    @command("t-max", consequence="c" * MAX_CONSEQUENCE)
    def f() -> None: ...

    mark = f.mark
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

    mark = f.mark
    assert mark is not None and mark.applies_to == ()


def test_applies_to_one_type_or_a_sequence_is_kept_as_a_tuple() -> None:
    from kelpye.interfaces.text.buffer_type import PROMPT, TEXT

    @command(applies_to=TEXT)
    def one() -> None: ...

    @command(applies_to=[TEXT, PROMPT])
    def two() -> None: ...

    assert one.mark.applies_to == (TEXT,)
    assert two.mark.applies_to == (TEXT, PROMPT)


@pytest.mark.parametrize("bad", ["text", ["text"], 3, [None]])
def test_applies_to_anything_but_buffer_types_raises_type_error(bad: object) -> None:
    with pytest.raises(TypeError):
        command(applies_to=bad)  # type: ignore[arg-type]


def test_jump_is_recorded_on_the_mark() -> None:
    @command()
    def stay() -> None: ...

    @command(jump=True)
    def go() -> None: ...

    assert stay.mark.jump is False
    assert go.mark.jump is True


def test_internal_is_marked_and_its_name_has_a_double_dash() -> None:
    @command("x--click", internal=True)
    def click() -> None: ...

    @command(internal=True)
    def x__drag() -> None: ...

    assert click.mark.internal is True
    assert x__drag.mark.name == "x--drag"


@pytest.mark.parametrize(("name", "internal"), [("x--click", False), ("x-click", True)])
def test_internal_and_a_double_dash_must_agree(name: str, internal: bool) -> None:
    with pytest.raises(ValueError, match="internal"):
        @command(name, internal=internal)
        def f() -> None: ...
