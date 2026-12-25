"""The keys the assistant offers at its Buffer Types."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant_entry_open,
    assistant_entry_toggle,
    assistant_files_undo,
    assistant_input_recall,
    assistant_submit,
    assistant_submit_now,
    assistant_turn_diff,
    assistant_turn_goto,
    assistant_turn_toggle,
)
from kelpye_core_plugins.editing.interfaces.commands import newline_insert

TYPING_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_submit), KeyBind("M-RET", assistant_submit_now),
    *(KeyBind(k, newline_insert) for k in ("S-RET", "C-j")),
    *(KeyBind(k, assistant_input_recall.with_args(delta=-1)) for k in ("<up>", "C-p")),
    *(KeyBind(k, assistant_input_recall.with_args(delta=1)) for k in ("<down>", "C-n")),
)
"""At ``ASSISTANT & LIVE_INPUT``, over those every Console has there."""

BRANCHES_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_turn_goto), KeyBind("TAB", assistant_turn_toggle),
    KeyBind("d", assistant_turn_diff), KeyBind("u", assistant_files_undo),
)

BROWSE_KEYS: tuple[KeyBind, ...] = (
    KeyBind("RET", assistant_entry_open), KeyBind("TAB", assistant_entry_toggle),
)
"""At ``ASSISTANT & NORMAL``, over those every Console has there."""
