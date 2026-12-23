"""The keys bufferline offers on its bar."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.bufferline.interfaces.commands import bufferline__click, bufferline__close_click
from kelpye_core_plugins.editing.interfaces.commands import ignore

_IGNORED = (*(f"<mouse-{b}{s}>" for b in (1, 2, 3) for s in ("-release", "-drag")), "<mouse-3>",
            "<double-mouse-1>", "<triple-mouse-1>", "<wheel-up>", "<wheel-down>", "<wheel-left>", "<wheel-right>")

BAR_KEYS: tuple[KeyBind, ...] = (
    KeyBind("<mouse-1>", bufferline__click),
    KeyBind("<mouse-2>", bufferline__close_click),
    *(KeyBind(k, ignore) for k in _IGNORED),
)
"""At ``BUFFERLINE``, with no Key State: every mouse key, so nothing else acts on the bar."""
