"""The ``theme`` Plugin (``theme/interfaces``): colour themes from TOML
files, chosen with ``theme.name`` or, for the session, ``load-theme``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.theme.interfaces import PLUGIN


class ThemePlugin(Plugin):
    name: ClassVar[str] = PLUGIN

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.theme.implementations.themes import Themes
        from kelpye_core_plugins.theme.interfaces import SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        Themes(api).activate()  # applies theme.name when the load ends (LoadEnded)
