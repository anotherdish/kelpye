"""The ``prettyview`` Plugin (``prettyview/interfaces``): named presets of
View chrome, chosen with ``prettyview.preset`` or, for the session,
``prettyview-preset``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.prettyview.interfaces import PLUGIN


class PrettyviewPlugin(Plugin):
    name: ClassVar[str] = PLUGIN

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.runtime.events import SettingChanged
        from kelpye_core_plugins.prettyview.implementations.presets import Presets
        from kelpye_core_plugins.prettyview.interfaces import PRESET, SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        presets = Presets(api)
        presets.register()
        api.subscribe(SettingChanged, presets.configured)
        presets.apply(api.settings.get(PRESET))
