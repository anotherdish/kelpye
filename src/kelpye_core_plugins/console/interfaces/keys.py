"""The keys every Console shares."""

from __future__ import annotations

from kelpye.interfaces.ui.console import Caret
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.console.interfaces.commands import console__mouse, console_browse, console_paste, console_type

TYPING_KEYS: tuple[KeyBind, ...] = (
    KeyBind("ESC", console_browse),
    KeyBind("<mouse-1>", console__mouse.with_args(action="click")),
    KeyBind("<mouse-1-drag>", console__mouse.with_args(action="drag")),
)
"""At ``CONSOLE & LIVE_INPUT``, with editing's ``LINE_KEYS``; typed text inserts (the Keymap's default)."""

BROWSE_KEYS: tuple[KeyBind, ...] = (
    *(KeyBind(k, console_type.with_args(at=Caret.HERE)) for k in ("i", "I", "<insert>")),
    KeyBind("a", console_type.with_args(at=Caret.AFTER)),
    *(KeyBind(k, console_type.with_args(at=Caret.END)) for k in ("A", "o", "O", "q")),
    KeyBind("p", console_paste.with_args(after=True)), KeyBind("P", console_paste.with_args(after=False)),
    KeyBind("C-v", console_paste.with_args(clipboard=True)),
)
"""At ``CONSOLE & NORMAL``."""
