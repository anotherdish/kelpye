"""The keys the assistant offers at its Buffer Types."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant__mouse,
    assistant_browse,
    assistant_entry_open,
    assistant_entry_toggle,
    assistant_files_undo,
    assistant_input_recall,
    assistant_paste,
    assistant_submit,
    assistant_submit_now,
    assistant_turn_diff,
    assistant_turn_goto,
    assistant_turn_toggle,
    assistant_type,
)
from kelpye_core_plugins.editing.interfaces.commands import newline_insert

TYPING_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_submit), KeyBind("M-RET", assistant_submit_now),
    *(KeyBind(k, newline_insert) for k in ("S-RET", "C-j")),
    *(KeyBind(k, assistant_input_recall.with_args(delta=-1)) for k in ("<up>", "C-p")),
    *(KeyBind(k, assistant_input_recall.with_args(delta=1)) for k in ("<down>", "C-n")),
    KeyBind("ESC", assistant_browse),
    KeyBind("<mouse-1>", assistant__mouse.with_args(action="click")),
    KeyBind("<mouse-1-drag>", assistant__mouse.with_args(action="drag")),
    KeyBind("<wheel-up>", assistant__mouse.with_args(action="wheel-up")),
    KeyBind("<wheel-down>", assistant__mouse.with_args(action="wheel-down")),
)
"""At ``ASSISTANT & LIVE_INPUT``, with editing's ``LINE_KEYS``; typed text inserts (the Keymap's default)."""

BRANCHES_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_turn_goto), KeyBind("TAB", assistant_turn_toggle),
    KeyBind("d", assistant_turn_diff), KeyBind("u", assistant_files_undo),
)

BROWSE_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_entry_open), KeyBind("TAB", assistant_entry_toggle),
    *(KeyBind(k, assistant_type.with_args(at="here")) for k in ("i", "I", "<insert>")),
    KeyBind("a", assistant_type.with_args(at="after")),
    *(KeyBind(k, assistant_type.with_args(at="end")) for k in ("A", "o", "O", "q")),
    KeyBind("p", assistant_paste.with_args(after=True)), KeyBind("P", assistant_paste.with_args(after=False)),
)
"""For evil's ``NORMAL``."""
