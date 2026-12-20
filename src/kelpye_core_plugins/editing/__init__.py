"""The ``editing`` Plugin: named, typed editing commands and the
``editing`` Service. Keymap Plugins such as ``evil`` and agents share its
vocabulary; it binds only ``q`` (close-view) in ``SPECIAL`` Buffers, and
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
        KeyBind("SPC", "execute-command"),
        KeyBind(":", "execute-command"),
        KeyPrefix("f", "file"),
        KeyBind("f F", "find-file"),
        KeyBind("f s", "save-buffer"),
        KeyBind("f w", "write-file"),
        KeyBind("f S", "save-all"),
        KeyBind("f R", "revert-buffer"),
        KeyPrefix("b", "buffer"),
        KeyBind("b B", "switch-buffer"),
        KeyBind("b d", "kill-buffer"),
        KeyBind("b n", "next-buffer"),
        KeyBind("b p", "previous-buffer"),
        KeyPrefix("w", "view"),
        KeyBind("w v", "split-view", {"side": "right"}),
        KeyBind("w s", "split-view", {"side": "down"}),
        *(KeyBind(f"w {k}", "focus-view", {"direction": d}) for k, d in _DIRECTIONS.items()),
        *(KeyBind(f"w {k.upper()}", "move-view", {"direction": d}) for k, d in _DIRECTIONS.items()),
        KeyBind("w c", "close-view"),
        KeyBind("w o", "close-other-views"),
        KeyBind("w z", "toggle-zoom-view"),
        KeyPrefix("h", "help"),
        KeyBind("h K", "describe-key"),
        KeyBind("h C", "describe-command"),
        KeyBind("h S", "describe-setting"),
        KeyBind("h F", "describe-face"),
        KeyBind("h a", "describe-activities"),
    )
    # Text, Selections, Views, Buffers by name, prompts and help. Left to prompt: find-file,
    # revert-buffer (read files), save-buffer, save-all, write-file (write them), kill-buffer
    # (can drop unsaved changes), end-activity (ends what another Plugin began).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        "prompt-*": "allow",                     # answering prompts the agent may answer
        **dict.fromkeys((
            "apply-edits", "change-case", "close-other-views", "close-view", "collapse-selections", "delete",
            "delete-range", "describe-activities", "describe-command", "describe-key", "describe-setting",
            "describe-face",
            "digit-argument",
            "execute-command",                   # M-x: the Command picked is checked itself
            "focus-view", "goto-line", "ignore", "insert-newline", "insert-tab", "insert-text", "join-lines",
            "move", "move-view", "negative-argument", "next-buffer", "open-line", "previous-buffer", "recenter",
            "redo", "replace-range", "scroll", "scroll-page", "select-all", "select-object", "select-ranges",
            "shift-lines", "split-view", "switch-buffer", "toggle-zoom-view", "transpose-chars", "undo",
            "undo-travel", "universal-argument",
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
        api.at(SPECIAL).keymap.bind(KeyBind("q", "close-view"))  # Buffers a Plugin owns: image, review, Console
