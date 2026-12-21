"""The ``editing`` Plugin: named, typed editing commands and the
``editing`` Service. Keymap Plugins such as ``evil`` and agents share its
vocabulary. It offers its file, buffer, window and help commands in the core
Keyspaces, and ``q`` (view-close) in ``SPECIAL`` Buffers.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import BUFFER, FILE, HELP, WINDOW
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing.interfaces import Editing

_DIRECTIONS = {"h": "left", "j": "down", "k": "up", "l": "right"}


class EditingPlugin(Plugin):
    name: ClassVar[str] = "editing"
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(FILE, KeyBind("s", "buffer-save"), KeyBind("S", "buffers-save"), KeyBind("w", "buffer-write"),
                 KeyBind("R", "buffer-revert")),
        KeyOffer(BUFFER, KeyBind("d", "buffer-kill")),
        KeyOffer(WINDOW,
                 KeyBind("v", "view-split", {"side": "right"}),
                 KeyBind("s", "view-split", {"side": "down"}),
                 *(KeyBind(k, "view-focus", {"direction": d}) for k, d in _DIRECTIONS.items()),
                 *(KeyBind(k.upper(), "view-move", {"direction": d}) for k, d in _DIRECTIONS.items()),
                 KeyBind("c", "view-close"),
                 KeyBind("q", "view-close"),
                 KeyBind("o", "view-others-close"),
                 KeyBind("z", "view-zoom-toggle"),
                 KeyBind(">", "view-resize", {"axis": "width", "by": 1}),
                 KeyBind("<", "view-resize", {"axis": "width", "by": -1}),
                 KeyBind("+", "view-resize", {"axis": "height", "by": 1}),
                 KeyBind("-", "view-resize", {"axis": "height", "by": -1}),
                 KeyBind("=", "view-balance")),
        KeyOffer(HELP, KeyBind("k", "key-describe"), KeyBind("f", "command-describe"),
                 KeyBind("v", "setting-describe"), KeyBind("F", "face-describe"), KeyBind("A", "activities-show")),
        KeyOffer(None, KeyBind("q", "view-close"), at=SPECIAL),  # Buffers a Plugin owns: image, review, Console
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
            "undo-travel", "argument-universal", "view-resize", "view-balance",
        ), "allow"),
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.editing.implementations import commands, help
        from kelpye_core_plugins.editing.implementations.service import SETTINGS, EditingService

        for setting in SETTINGS:
            api.declare_setting(setting)
        service = EditingService(api)
        api.provide(Editing, service)
        commands.register(api, service)
        help.register(api)
