"""Key tables: ``WHEEL_KEYS``, which ``editing`` offers, and ``LINE_KEYS``, for other Plugins to offer."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing.interfaces import Unit
from kelpye_core_plugins.editing.interfaces.commands import clipboard_paste, delete, move, pointer_scroll, undo

WHEEL_KEYS: tuple[KeyBind, ...] = (
    KeyBind("<wheel-up>", pointer_scroll.with_args(rows=-3)), KeyBind("<wheel-down>", pointer_scroll.with_args(rows=3)),
)
"""At ``LIVE_INPUT``, so every Buffer typed into scrolls; a Buffer Type's own keys there win (a terminal's)."""

LINE_KEYS: tuple[KeyBind, ...] = (
    *(KeyBind(k, move.with_args(unit=Unit.CHAR, count=-1)) for k in ("<left>", "C-b")),
    *(KeyBind(k, move.with_args(unit=Unit.CHAR)) for k in ("<right>", "C-f")),
    KeyBind("M-b", move.with_args(unit=Unit.WORD_START, count=-1)),
    KeyBind("M-f", move.with_args(unit=Unit.WORD_END)),
    *(KeyBind(k, move.with_args(unit=Unit.LINE_START)) for k in ("<home>", "C-a")),
    *(KeyBind(k, move.with_args(unit=Unit.LINE_END)) for k in ("<end>", "C-e")),
    KeyBind("DEL", delete.with_args(unit=Unit.CHAR, count=-1)),
    *(KeyBind(k, delete.with_args(unit=Unit.CHAR)) for k in ("<delete>", "C-d")),
    *(KeyBind(k, delete.with_args(unit=Unit.WORD_START, count=-1)) for k in ("C-w", "M-DEL")),
    KeyBind("M-d", delete.with_args(unit=Unit.WORD_END)),
    KeyBind("C-k", delete.with_args(unit=Unit.LINE_END)),
    KeyBind("C-u", delete.with_args(unit=Unit.LINE_START)),
    *(KeyBind(k, undo) for k in ("C-/", "C-_")),
    *(KeyBind(k, clipboard_paste) for k in ("C-v", "s-v")),
)
"""Readline's keys and paste, for a Plugin's own typing Buffers, such as the Python
Console's and the assistant's."""
