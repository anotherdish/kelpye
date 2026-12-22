"""The ``filedial`` Plugin: move the current file by editing its path
(``filedial-file-move``, ``m`` in the ``FILE`` Keyspace), and pick files from
a directory that can be walked (``filedial-dir-pick``, ``M--``)."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.core_defaults import FILE, PLAIN, TYPING
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.filedial.implementations.picker import DirPicker
from kelpye_core_plugins.filedial.interfaces import DIR_PICK, FILE_MOVE, MOVE_FINISH, MOVE_PATH, PLUGIN
from kelpye_core_plugins.findandpick import FindAndPickPlugin

_CANCEL = {"accept": False}
_UNUSED = ("<up>", "<down>", "C-n", "C-p", "TAB", "<backtab>", "M-x")
_MOTIONS = {"j": "down", "k": "up", "g g": "buffer-start", "G": "buffer-end"}


class FiledialPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EvilPlugin, FindAndPickPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(FILE, KeyBind("m", FILE_MOVE)),
        KeyOffer(PLAIN, KeyBind("M--", DIR_PICK)),
        KeyOffer(TYPING, KeyBind("M--", DIR_PICK)),
        # The path float: evil's prompt keys, less a prompt's candidates and history.
        KeyOffer(None, KeyBind("RET", MOVE_FINISH), *(KeyBind(k, "ignore") for k in _UNUSED), at=MOVE_PATH),
        KeyOffer(None, *(KeyBind(k, MOVE_FINISH, _CANCEL) for k in ("ESC", "C-[", "q")),
                 *(KeyBind(k, "evil-move", {"motion": m}) for k, m in _MOTIONS.items()), at=MOVE_PATH, state=NORMAL),
    )
    # Both Commands are left to prompt: one moves files, the other lists them.

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.filedial.implementations import commands

        api.register_buffer_type(MOVE_PATH)
        at = api.at(MOVE_PATH)
        at.values.set(core_settings.INITIAL_KEY_STATE, NORMAL)
        at.values.set(core_settings.DEDICATED, True)
        at.values.set(core_settings.WRAP, core_settings.Wrap.CHAR)
        api.register_extension(DirPicker)
        commands.register(api)


__all__ = ["FiledialPlugin"]
