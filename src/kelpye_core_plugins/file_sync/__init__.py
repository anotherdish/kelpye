"""The ``file-sync`` Plugin (``plugins/file_sync.py``): keeps open Buffers in
step with files changed outside kelpye, asking only when the change overlaps
unsaved edits (by default). Its review keys are ``REVIEW_KEYS``, bound only
at ``REVIEW_BUFFER``, the review's Buffer Type; it offers ``f d``
(``file-sync-review``) as a leader key.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix

from kelpye_core_plugins.file_sync.interfaces import DEFER, GOTO, NEXT_HUNK, PLUGIN, PREVIOUS_HUNK, REVIEW
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi


class FileSyncPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("f", "file"),
        KeyBind("f d", REVIEW),
    )
    # Moving through a review. Left to prompt: file-sync-review, and accepting or rejecting
    # hunks (they reconcile a Buffer with its file on disk).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(
        dict.fromkeys((DEFER, GOTO, NEXT_HUNK, PREVIOUS_HUNK), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.file_sync.interfaces import MAX_DIFF_BYTES, PROMPT, REVIEW_BUFFER, REVIEW_KEYS
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            BufferClosed,
            BufferSaved,
            FileChangedOnDisk,
            PromptChanged,
            ViewClosed,
            ViewFocused,
        )
        from kelpye.interfaces.ui.keymap import KeyBind
        from kelpye.interfaces.ui.style import Style
        from kelpye_core_plugins.file_sync.implementations import review
        from kelpye_core_plugins.file_sync.implementations.controller import FileSync

        api.declare_setting(PROMPT)
        api.declare_setting(MAX_DIFF_BYTES)
        for name, style, doc in (
            (review.ADDED, Style(inherit=("success",)), "A review's lines from the file on disk."),
            (review.REMOVED, Style(inherit=("error",)), "A review's lines from the Buffer."),
            (review.HEADER, Style(bold=True), "A review's title and hunk headers."),
            (review.CONFLICT, Style(inherit=("warning",), bold=True), "The header of a hunk that overlaps unsaved edits."),
        ):
            api.declare_setting(core_settings.face(name, style, doc))
        api.register_buffer_type(REVIEW_BUFFER)
        api.at(REVIEW_BUFFER).keymap.bind(*(KeyBind(keys, name) for keys, name in REVIEW_KEYS))
        sync = FileSync(api)
        for fn in sync.commands():
            api.register_command(fn)
        api.add_middleware(sync.guard_save)
        api.subscribe(FileChangedOnDisk, sync.on_file_changed)
        api.subscribe(BufferChanged, sync.on_buffer_changed)
        api.subscribe(BufferSaved, sync.on_buffer_gone)
        api.subscribe(BufferClosed, sync.on_buffer_gone)
        api.subscribe(ViewFocused, sync.on_view_focused)
        api.subscribe(ViewClosed, sync.on_view_closed)
        api.subscribe(PromptChanged, sync.on_prompt_changed)
