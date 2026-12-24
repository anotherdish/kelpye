"""The ``filedial`` Plugin: move the current file by editing its path
(``filedial-file-move``, ``m`` in the ``FILE`` group), and pick files from
a directory that can be walked (``filedial-dir-pick``, ``M--``)."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.core_defaults import FILE, PLAIN, TYPING
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing.interfaces.commands import ignore
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.evil.interfaces.commands import evil_move
from kelpye_core_plugins.filedial.implementations.picker import DirPicker
from kelpye_core_plugins.filedial.interfaces import MOVE_PATH, PLUGIN
from kelpye_core_plugins.filedial.interfaces.commands import (
    filedial__move_finish,
    filedial_dir_pick,
    filedial_file_move,
)
from kelpye_core_plugins.findandpick import FindAndPickPlugin

_CANCEL = {"accept": False}
_UNUSED = ("<up>", "<down>", "C-n", "C-p", "TAB", "<backtab>", "M-x")
_MOTIONS = {"j": "down", "k": "up", "g g": "buffer-start", "G": "buffer-end"}


class FiledialPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EvilPlugin, FindAndPickPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(FILE, KeyBind("m", filedial_file_move)),
        KeyOffer(PLAIN, KeyBind("M--", filedial_dir_pick)),
        KeyOffer(TYPING, KeyBind("M--", filedial_dir_pick)),
        # The path float: evil's prompt keys, less a prompt's candidates and history.
        KeyOffer(None, KeyBind("RET", filedial__move_finish), *(KeyBind(k, ignore) for k in _UNUSED), scope=MOVE_PATH),
        KeyOffer(None, *(KeyBind(k, filedial__move_finish.with_args(**_CANCEL)) for k in ("ESC", "C-[", "q")),
                 *(KeyBind(k, evil_move.with_args(motion=m)) for k, m in _MOTIONS.items()),
                 scope=MOVE_PATH & NORMAL),
    )
    # Both Commands are left to prompt: one moves files, the other lists them.

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.ui.view_type import INPUT
        from kelpye_core_plugins.filedial.implementations import commands

        api.register_buffer_type(MOVE_PATH)
        scoped = api.in_scope(MOVE_PATH)
        scoped.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        scoped.values.set(core_settings.DEDICATED, True)
        scoped.values.set(core_settings.WRAP, core_settings.Wrap.CHAR)
        api.register_extension(DirPicker)
        commands.register(api)


__all__ = ["FiledialPlugin"]
