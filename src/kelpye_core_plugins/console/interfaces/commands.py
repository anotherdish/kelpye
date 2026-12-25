"""The console Plugin's Command declarations."""

from __future__ import annotations

from typing import Literal

from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye.interfaces.text.buffer_type import CONSOLE
from kelpye.interfaces.ui.console import Caret


@abstract_command("console-browse", applies_to=CONSOLE, label="browse")
def console_browse() -> None:
    """Stop typing: move through, search and copy the whole Buffer with vim's keys. What you were typing is
    kept as it is; in a terminal, the text is the scrollback and screen as of now (copy mode)."""


@abstract_command("console-type", applies_to=CONSOLE, label="type")
def console_type(at: Caret = Caret.END) -> None:
    """Type again: at the cursor, after it, or at the input's end, where a cursor outside the input goes
    too. In a terminal, keys go to the program again."""


@abstract_command("console-paste", applies_to=CONSOLE, label="paste",
                  consequence="Put a register or your clipboard in what you are typing")
def console_paste(after: bool = True, clipboard: bool = False, count: int | None = None,
                  register: str | None = None) -> None:
    """Type again and insert a register (default: evil's unnamed one), or the clipboard, after the cursor
    or at it. Not in a terminal, which has terminal-paste."""


@abstract_command("console--mouse", applies_to=CONSOLE, label="mouse", internal=True)
def console__mouse(action: Literal["click", "drag"]) -> None:
    """The mouse while typing: a click or drag in the input places the cursor or selects, and a click
    above it browses from there."""
