"""The ``editing`` Plugin: named, typed editing commands and the
``editing`` Service. Keymap Plugins such as ``evil`` and agents share its
vocabulary. It offers its file, buffer, window and help commands in the core
groups, ``q`` (view-close) in ``SPECIAL`` Buffers and the wheel in ``LIVE_INPUT``. In ``WINDOW``,
``d`` leads the dock keys: ``d h``/``d l``/``d j`` toggle the left, right and
bottom docks, ``d H``/``d L``/``d J`` focus them, ``d m`` moves this View to
a Region it asks for.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import BUFFER, FILE, HELP, WINDOW
from kelpye.interfaces.runtime.agent_permissions import Glob, PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import Axis, Direction, Region
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.editing.interfaces import Editing
from kelpye_core_plugins.editing.interfaces.commands import (
    activities_show,
    argument_digit,
    argument_negative,
    argument_universal,
    buffer_kill,
    buffer_next,
    buffer_previous,
    buffer_revert,
    buffer_save,
    buffer_select,
    buffer_switch,
    buffer_write,
    buffers_save,
    case_change,
    chars_transpose,
    command_describe,
    delete,
    dock_focus,
    dock_toggle,
    edits_apply,
    face_describe,
    ignore,
    indent_insert,
    key_describe,
    line_goto,
    line_open,
    lines_join,
    lines_shift,
    move,
    newline_insert,
    object_select,
    page_scroll,
    pointer_scroll,
    range_delete,
    range_replace,
    ranges_select,
    recenter,
    redo,
    scroll,
    selections_collapse,
    setting_describe,
    text_insert,
    undo,
    undo_travel,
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
from kelpye_core_plugins.editing.interfaces.keys import WHEEL_KEYS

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
                 *(KeyBind(f"d {k.upper()}", dock_toggle.with_args(region=r)) for k, r in _DOCKS.items()),
                 *(KeyBind(f"d {k}", dock_focus.with_args(region=r)) for k, r in _DOCKS.items()),
                 KeyBind("d d", dock_toggle),
                 KeyBind("d m", view_region_move)),
        KeyOffer(HELP, KeyBind("f", command_describe),
                 KeyBind("v", setting_describe), KeyBind("F", face_describe), KeyBind("A", activities_show)),
        KeyOffer(None, KeyBind("q", view_close), scope=SPECIAL),  # Buffers a Plugin owns: image, review, Console
        KeyOffer(None, *WHEEL_KEYS, scope=LIVE_INPUT),
    )
    # Text, Selections, Views, Buffers by name, prompts and help. Left to prompt: file-open,
    # buffer-revert (read files), buffer-save, buffers-save, buffer-write (write them), buffer-kill
    # (can drop unsaved changes), activity-stop (ends what another Plugin began), clipboard-paste
    # (reads your clipboard).
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({
        Glob("prompt-*"): "allow",                     # answering prompts the agent may answer
        **dict.fromkeys((
            edits_apply, case_change, view_others_close, view_close, selections_collapse, delete,
            range_delete, activities_show, command_describe, key_describe, setting_describe,
            face_describe,
            argument_digit,
            view_focus, line_goto, ignore, newline_insert, indent_insert, text_insert, lines_join,
            move, view_move, argument_negative, buffer_next, line_open, buffer_previous, recenter,
            redo, range_replace, scroll, page_scroll, pointer_scroll, buffer_select, object_select, ranges_select,
            lines_shift, view_split, buffer_switch, view_zoom_toggle, chars_transpose, undo,
            undo_travel, argument_universal, view_resize, view_balance, view_region_move, dock_toggle,
            dock_focus,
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
