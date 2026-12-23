"""The ``theme`` Plugin (``theme/interfaces``): colour themes from TOML
files, chosen with ``theme.name`` or, for the session, ``theme-load``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import HELP
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.theme.interfaces import PLUGIN
from kelpye_core_plugins.theme.interfaces.commands import theme_list, theme_load


class ThemePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (KeyOffer(HELP, KeyBind("t", theme_load)),)
    # theme-load writes Configuration, so agents are refused it anyway; deny shows agents
    # that up front (agent-commands-list lists each policy) and never asks you.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({theme_list: "allow", theme_load: "deny"})

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.theme.implementations.themes import Themes
        from kelpye_core_plugins.theme.interfaces import SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        Themes(api).activate()  # applies theme.name when the load ends (LoadEnded)
