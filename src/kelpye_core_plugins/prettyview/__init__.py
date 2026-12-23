"""The ``prettyview`` Plugin (``prettyview/interfaces``): named presets of
View chrome, chosen with ``prettyview.preset`` or, for the session,
``prettyview-preset-set``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.prettyview.interfaces import PLUGIN
from kelpye_core_plugins.prettyview.interfaces.commands import prettyview_preset_set


class PrettyviewPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # It writes Configuration, so agents are refused it anyway; deny says so up front.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({prettyview_preset_set: "deny"})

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
