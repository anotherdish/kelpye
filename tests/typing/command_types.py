"""Static contract for runtime/declaration.py, checked by ``pyrefly check tests/typing/*.py``.

Each ``pyrefly: ignore`` is a mistake the checker must report: with
``--error unused-ignore`` it fails if one is accepted.
"""

from __future__ import annotations

from typing import Literal, assert_type

from kelpye.interfaces.runtime.command import Commands
from kelpye.interfaces.runtime.declaration import ASKED, CommandCall, abstract_command, implements
from kelpye.interfaces.ui.keymap import KeyBind


@abstract_command("t-split")
def split(side: Literal["right", "down"] = "right") -> None:
    """Split."""


@abstract_command("t-open")
def open_file(path: str = ASKED, line: int = 1) -> bool:
    """Open."""
    ...


@abstract_command("t-goto")
def goto(line: int) -> None:
    """Go to a line."""


BINDS = (
    KeyBind("a", split),
    KeyBind("b", split.with_args(side="down")),
    KeyBind("c", open_file),  # asked for
    KeyBind("d", open_file.with_args(line=3)),
    KeyBind("e", goto.with_args(3)),
)

split.with_args(side="up")  # pyrefly: ignore[bad-argument-type]
split.with_args(sdie="down")  # pyrefly: ignore[unexpected-keyword]
goto.with_args()  # pyrefly: ignore[missing-argument]


@implements(open_file)
async def opened(path: str, line: int) -> bool:
    return True


async def runs(commands: Commands) -> None:
    assert_type(open_file.with_args(line=1), CommandCall[bool])
    assert_type(await commands.run(open_file), bool | None)
    assert_type(await commands.run(open_file.with_args("x")), bool | None)
    await commands.run("t-open", path="x")
