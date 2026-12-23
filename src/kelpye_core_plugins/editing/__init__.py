"""The ``editing`` Plugin: named, typed editing commands and the
``editing`` Service. Keymap Plugins such as ``evil`` and agents share its
vocabulary. It offers its file, buffer, window and help commands in the core
Keyspaces, and ``q`` (view-close) in ``SPECIAL`` Buffers. In ``WINDOW``,
``d`` leads the dock keys: ``d h``/``d l``/``d j`` toggle the left, right and
bottom docks, ``d H``/``d L``/``d J`` focus them, ``d m`` moves this View to
a Region it asks for.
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
from kelpye.interfaces.ui.view import Axis, Direction, Region
from kelpye_core_plugins.editing.interfaces import Editing
from kelpye_core_plugins.editing.interfaces.commands import (
    activities_show,
    buffer_kill,
    buffer_revert,
    buffer_save,
    buffer_write,
    buffers_save,
    command_describe,
    dock_focus,
    dock_toggle,
    face_describe,
    setting_describe,
    view_balance,
    view_close,
    view_focus,
    view_move,
    view_others_close,
    view_region_move,
    view_resize,
    view_split,
    view_zoom_toggle,
)

_DIRECTIONS = {"h": Direction.LEFT, "j": Direction.DOWN, "k": Direction.UP, "l": Direction.RIGHT}
_DOCKS = {"h": Region.LEFT, "j": Region.BOTTOM, "l": Region.RIGHT}


class EditingPlugin(Plugin):
    name: ClassVar[str] = "editing"
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(FILE, KeyBind("s", buffer_save), KeyBind("S", buffers_save), KeyBind("w", buffer_write),
                 KeyBind("R", buffer_revert)),
        KeyOffer(BUFFER, KeyBind("d", buffer_kill)),
        KeyOffer(WINDOW,
                 KeyBind("v", view_split.with_args(side=Direction.RIGHT)),
                 KeyBind("s", view_split.with_args(side=Direction.DOWN)),
                 *(KeyBind(k, view_focus.with_args(direction=d)) for k, d in _DIRECTIONS.items()),
                 *(KeyBind(k.upper(), view_move.with_args(direction=d)) for k, d in _DIRECTIONS.items()),
                 KeyBind("c", view_close),
                 KeyBind("q", view_close),
                 KeyBind("o", view_others_close),
                 KeyBind("z", view_zoom_toggle),
                 KeyBind(">", view_resize.with_args(axis=Axis.WIDTH, by=1)),
                 KeyBind("<", view_resize.with_args(axis=Axis.WIDTH, by=-1)),
                 KeyBind("+", view_resize.with_args(axis=Axis.HEIGHT, by=1)),
                 KeyBind("-", view_resize.with_args(axis=Axis.HEIGHT, by=-1)),
                 KeyBind("=", view_balance),
                 *(KeyBind(f"d {k}", dock_toggle.with_args(region=r)) for k, r in _DOCKS.items()),
                 *(KeyBind(f"d {k.upper()}", dock_focus.with_args(region=r)) for k, r in _DOCKS.items()),
                 KeyBind("d m", view_region_move)),
        KeyOffer(HELP, KeyBind("f", command_describe),
                 KeyBind("v", setting_describe), KeyBind("F", face_describe), KeyBind("A", activities_show)),
        KeyOffer(None, KeyBind("q", view_close), at=SPECIAL),  # Buffers a Plugin owns: image, review, Console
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
            "view-focus", "line-goto", "ignore", "newline-insert", "indent-insert", "text-insert", "lines-join",
            "move", "view-move", "argument-negative", "buffer-next", "line-open", "buffer-previous", "recenter",
            "redo", "range-replace", "scroll", "page-scroll", "buffer-select", "object-select", "ranges-select",
            "lines-shift", "view-split", "buffer-switch", "view-zoom-toggle", "chars-transpose", "undo",
            "undo-travel", "argument-universal", "view-resize", "view-balance", "view-region-move", "dock-toggle",
            "dock-focus",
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
