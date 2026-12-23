"""The keys the terminal offers, where every other key goes to the program."""

from __future__ import annotations

from kelpye.interfaces.commands import command_execute
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.terminal.interfaces.commands import (
    terminal__mouse,
    terminal__read_only,
    terminal_copy,
    terminal_copy_mode,
    terminal_copy_mode_stop,
    terminal_key_quote,
    terminal_keys_send,
    terminal_link_open,
    terminal_paste,
    terminal_restart,
)

_MOUSE_KEYS: tuple[KeyBind, ...] = (
    *(KeyBind(k, terminal__mouse) for k in (
        *(f"<mouse-{b}{s}>" for b in (1, 2, 3) for s in ("", "-release", "-drag")),
        "<double-mouse-1>", "<triple-mouse-1>", "<wheel-up>", "<wheel-down>", "<wheel-left>", "<wheel-right>")),
    # Ctrl-click; Cmd-click (Qt on macOS swaps the two)
    *(KeyBind(k, terminal_link_open) for k in ("C-<mouse-1>", "s-<mouse-1>")),
)

TERMINAL_KEYS: tuple[KeyBind, ...] = (
    KeyBind("M-x", command_execute),  # the command picker, as in every other Buffer
    KeyBind("C-v", terminal_paste), KeyBind("s-v", terminal_paste),
    *_MOUSE_KEYS,
)
"""For ``TERMINAL`` at ``TERMINAL_TYPE``."""

ESCAPE_KEYS: tuple[KeyBind, ...] = (
    KeyBind("C-n", terminal_copy_mode),
    KeyBind("C-\\", terminal_keys_send.with_args(keys="C-\\")),
    KeyBind("g", terminal_keys_send.with_args(keys="C-g")),  # C-g itself can't be bound, even after a prefix
    KeyBind("C-v", terminal_keys_send.with_args(keys="C-v")),
    KeyBind("M-x", terminal_keys_send.with_args(keys="M-x")),
    KeyBind("M-SPC", terminal_keys_send.with_args(keys="M-SPC")),
    KeyBind("C-q", terminal_key_quote),
)
"""For ``TERMINAL_ESCAPE``, mounted at ``C-\\``."""

COPY_MODE_KEYS: tuple[KeyBind, ...] = (
    *(KeyBind(k, terminal_copy_mode_stop) for k in ("i", "a", "I", "A", "o", "O", "q", "<insert>")),
    KeyBind("r", terminal_restart),
    KeyBind("C-c", terminal_copy),
    *(KeyBind(k, terminal_paste) for k in ("p", "P", "C-v")),
    KeyBind("RET", terminal_link_open),
    *(KeyBind(k, terminal__read_only) for k in ("v", "V", "d", "c", "x", "X", "D", "C", "s", "S", "R",
                                                "~", "J", "u", "C-r", ".")),
    *_MOUSE_KEYS,
)
"""For evil's ``NORMAL`` at ``TERMINAL_TYPE``."""
