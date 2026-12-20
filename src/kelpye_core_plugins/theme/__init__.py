"""The ``theme`` Plugin (``theme/interfaces``): colour themes from TOML
files, chosen with ``theme.name`` or, for the session, ``theme-load``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye_core_plugins.theme.interfaces import LIST, LOAD, PLUGIN


class ThemePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("h", "help"),
        KeyBind("h t", LOAD),
    )
    # theme-load writes Configuration, so agents are refused it anyway; deny shows agents
    # that up front (agent-commands-list lists each policy) and never asks you.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({LIST: "allow", LOAD: "deny"})

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.theme.implementations.themes import Themes
        from kelpye_core_plugins.theme.interfaces import SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        Themes(api).activate()  # applies theme.name when the load ends (LoadEnded)
