"""The ``agent`` Plugin: the built-in Agent Tools (``plugins/agent.py``),
through which an Agent Session reads and drives kelpye. Each tool is an
``AgentTool`` Extension named ``agent-<tool>``; turn one off with its
``enabled`` Setting, e.g. ``agent-send-keys.enabled``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye_core_plugins.agent.interfaces import PLUGIN
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi


class AgentPlugin(Plugin):
    name: ClassVar[str] = PLUGIN

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.agent.implementations.tools import TOOLS

        for tool in TOOLS:
            api.register_extension(tool)
