"""The ``editing`` Plugin (ADR 0016): named, typed editing commands and the
``editing`` Service. It binds no keys; keymap Plugins such as ``evil`` and
agents share its vocabulary.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.plugins.editing import Editing
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi


class EditingPlugin(Plugin):
    name: ClassVar[str] = "editing"

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.editing.implementations import commands, help
        from kelpye_core_plugins.editing.implementations.service import SETTINGS, EditingService

        for setting in SETTINGS:
            api.declare_setting(setting)
        service = EditingService(api)
        api.provide(Editing, service)
        commands.register(api, service)
        help.register(api)
