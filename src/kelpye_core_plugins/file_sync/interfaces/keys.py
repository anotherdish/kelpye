"""The keys file_sync offers in a review."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.file_sync.interfaces.commands import (
    file_sync_hunk_accept,
    file_sync_hunk_goto,
    file_sync_hunk_next,
    file_sync_hunk_previous,
    file_sync_hunk_reject,
    file_sync_hunks_accept,
    file_sync_hunks_reject,
    file_sync_review_defer,
)

REVIEW_KEYS: tuple[KeyBind, ...] = (
    KeyBind("a", file_sync_hunk_accept),
    KeyBind("r", file_sync_hunk_reject),
    KeyBind("A", file_sync_hunks_accept),
    KeyBind("R", file_sync_hunks_reject),
    KeyBind("n", file_sync_hunk_next),
    KeyBind("p", file_sync_hunk_previous),
    KeyBind("RET", file_sync_hunk_goto),
    KeyBind("q", file_sync_review_defer),
)
"""At ``REVIEW_BUFFER``, with no Key State."""
