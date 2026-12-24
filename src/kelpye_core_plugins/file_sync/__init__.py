"""The ``file-sync`` Plugin (``plugins/file_sync.py``): keeps open Buffers in
step with files changed outside kelpye, asking only when the change overlaps
unsaved edits (by default). It offers its review keys, ``REVIEW_KEYS``, at
``REVIEW_BUFFER``, the review's Buffer Type, and ``d`` (``file-sync-review``)
in the ``FILE`` group.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import FILE
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.file_sync.interfaces import PLUGIN, REVIEW_BUFFER
from kelpye_core_plugins.file_sync.interfaces.commands import (
    file_sync_hunk_goto,
    file_sync_hunk_next,
    file_sync_hunk_previous,
    file_sync_review,
    file_sync_review_defer,
)
from kelpye_core_plugins.file_sync.interfaces.keys import REVIEW_KEYS


class FileSyncPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(FILE, KeyBind("d", file_sync_review)),
        KeyOffer(None, *REVIEW_KEYS, scope=REVIEW_BUFFER),
    )
    # Moving through a review. Left to prompt: file-sync-review, and accepting or rejecting
    # hunks (they reconcile a Buffer with its file on disk).
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        dict.fromkeys((
            file_sync_review_defer, file_sync_hunk_goto, file_sync_hunk_next, file_sync_hunk_previous,
        ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import (
            BufferChanged,
            BufferClosed,
            BufferSaved,
            FileChangedOnDisk,
            PromptChanged,
            ViewClosed,
            ViewFocused,
        )
        from kelpye.interfaces.ui.style import Style
        from kelpye_core_plugins.file_sync.implementations import review
        from kelpye_core_plugins.file_sync.implementations.controller import FileSync
        from kelpye_core_plugins.file_sync.interfaces import MAX_DIFF_BYTES, PROMPT, DiskReviews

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
        sync = FileSync(api)
        for fn in sync.commands():
            api.register_command(fn)
        api.provide(DiskReviews, sync)
        api.add_middleware(sync.guard_save)
        api.subscribe(FileChangedOnDisk, sync.on_file_changed)
        api.subscribe(BufferChanged, sync.on_buffer_changed)
        api.subscribe(BufferSaved, sync.on_buffer_gone)
        api.subscribe(BufferClosed, sync.on_buffer_gone)
        api.subscribe(ViewFocused, sync.on_view_focused)
        api.subscribe(ViewClosed, sync.on_view_closed)
        api.subscribe(PromptChanged, sync.on_prompt_changed)
