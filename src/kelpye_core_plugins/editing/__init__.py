"""The ``editing`` Plugin: named, typed editing commands and the
``editing`` Service. Keymap Plugins such as ``evil`` and agents share its
vocabulary; it binds only ``q`` (view-close) in ``SPECIAL`` Buffers, and
offers leader keys for its file, buffer, view and help commands.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye_core_plugins.editing.interfaces import Editing

_DIRECTIONS = {"h": "left", "j": "down", "k": "up", "l": "right"}


class EditingPlugin(Plugin):
    name: ClassVar[str] = "editing"
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyBind("SPC", "command-execute"),
        KeyBind(":", "command-execute"),
        KeyPrefix("f", "file"),
        KeyBind("f F", "file-open"),
        KeyBind("f s", "buffer-save"),
        KeyBind("f w", "buffer-write"),
        KeyBind("f S", "buffers-save"),
        KeyBind("f R", "buffer-revert"),
        KeyPrefix("b", "buffer"),
        KeyBind("b B", "buffer-switch"),
        KeyBind("b d", "buffer-kill"),
        KeyBind("b n", "buffer-next"),
        KeyBind("b p", "buffer-previous"),
        KeyPrefix("w", "view"),
        KeyBind("w v", "view-split", {"side": "right"}),
        KeyBind("w s", "view-split", {"side": "down"}),
        *(KeyBind(f"w {k}", "view-focus", {"direction": d}) for k, d in _DIRECTIONS.items()),
        *(KeyBind(f"w {k.upper()}", "view-move", {"direction": d}) for k, d in _DIRECTIONS.items()),
        KeyBind("w c", "view-close"),
        KeyBind("w o", "view-others-close"),
        KeyBind("w z", "view-zoom-toggle"),
        KeyPrefix("h", "help"),
        KeyBind("h K", "key-describe"),
        KeyBind("h C", "command-describe"),
        KeyBind("h S", "setting-describe"),
        KeyBind("h F", "face-describe"),
        KeyBind("h a", "activities-show"),
    )
    # Text, Selections, Views, Buffers by name, prompts and help. Left to prompt: file-open,
    # buffer-revert (read files), buffer-save, buffers-save, buffer-write (write them), buffer-kill
    # (can drop unsaved changes), activity-stop (ends what another Plugin began).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        "prompt-*": "allow",                     # answering prompts the agent may answer
        **dict.fromkeys((
            "edits-apply", "case-change", "view-others-close", "view-close", "selections-collapse", "delete",
            "range-delete", "activities-show", "command-describe", "key-describe", "setting-describe",
            "face-describe",
            "argument-digit",
            "command-execute",                   # M-x: the Command picked is checked itself
            "view-focus", "line-goto", "ignore", "newline-insert", "indent-insert", "text-insert", "lines-join",
            "move", "view-move", "argument-negative", "buffer-next", "line-open", "buffer-previous", "recenter",
            "redo", "range-replace", "scroll", "page-scroll", "buffer-select", "object-select", "ranges-select",
            "lines-shift", "view-split", "buffer-switch", "view-zoom-toggle", "chars-transpose", "undo",
            "undo-travel", "argument-universal",
        ), "allow"),
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.text.buffer_type import SPECIAL
        from kelpye_core_plugins.editing.implementations import commands, help
        from kelpye_core_plugins.editing.implementations.service import SETTINGS, EditingService

        for setting in SETTINGS:
            api.declare_setting(setting)
        service = EditingService(api)
        api.provide(Editing, service)
        commands.register(api, service)
        help.register(api)
        api.at(SPECIAL).keymap.bind(KeyBind("q", "view-close"))  # Buffers a Plugin owns: image, review, Console
