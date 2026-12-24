"""Static contract for runtime/declaration.py, checked by ``pyrefly check tests/typing/*.py``.

Each ``pyrefly: ignore`` is a mistake the checker must report: with
``--error unused-ignore`` it fails if one is accepted.
"""

from __future__ import annotations

from typing import Literal, assert_type

from kelpye.interfaces.runtime.command import CommandContext, Commands, command
from kelpye.interfaces.runtime.declaration import ASKED, CommandCall, abstract_command, implements
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.ui.keymap import KeyBind, KeyBindGroup, Keyboard, Keymap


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


@command("t-plain")
async def plain(ctx: CommandContext, count: int = 1) -> str:
    """A Command in one piece."""
    return ""


BINDS = (
    KeyBind("p", plain),
    KeyBind("q", plain.with_args(count=2)),
    KeyBind("a", split),
    KeyBind("b", split.with_args(side="down")),
    KeyBind("c", open_file),  # asked for
    KeyBind("d", open_file.with_args(line=3)),
    KeyBind("e", goto.with_args(3)),
)

KeyBind("f", "t-split")  # pyrefly: ignore[no-matching-overload]
KeyBind("g", goto)  # pyrefly: ignore[no-matching-overload]
GROUP = KeyBindGroup("t-group", "group")
assert_type(KeyBind("h", GROUP), KeyBind[KeyBindGroup])
OFFER = KeyOffer(GROUP, *BINDS)
KeyOffer(None, KeyBind("h", GROUP))  # pyrefly: ignore[bad-argument-type]


def places(keymap: Keymap, keyboard: Keyboard) -> None:
    keymap.bind(KeyBind("h", GROUP), *BINDS)
    keymap.group("i", GROUP).bind(KeyBind("j", plain))
    keymap.group(GROUP)  # pyrefly: ignore[missing-argument, bad-argument-type]
    keyboard.transient(KeyBind("h", GROUP))  # pyrefly: ignore[bad-argument-type]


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
    assert_type(await commands.run(plain), str | None)
    await commands.run("t-open", path="x")
