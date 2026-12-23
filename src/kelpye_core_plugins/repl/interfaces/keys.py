"""The keys repl offers in the Python Console."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.repl.interfaces.commands import (
    repl_console_complete,
    repl_console_history_move,
    repl_console_submit,
)

CONSOLE_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", repl_console_submit), KeyBind("TAB", repl_console_complete),
    *(KeyBind(k, repl_console_history_move.with_args(delta=-1)) for k in ("<up>", "C-p", "M-p")),
    *(KeyBind(k, repl_console_history_move.with_args(delta=1)) for k in ("<down>", "C-n", "M-n")),
)
"""For ``IPYTHON`` at ``REPL``, with editing's ``LINE_KEYS``; typed text inserts (the Keymap's default)."""
