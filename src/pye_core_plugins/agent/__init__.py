"""The ``agent`` Plugin: the built-in Agent Tools (``plugins/agent.py``),
through which an Agent Session reads and drives pye. Each tool is an
``AgentTool`` Extension named ``agent-<tool>``; turn one off with its
``enabled`` Setting, e.g. ``agent-send-keys.enabled``.
"""

from __future__ import annotations

from typing import ClassVar

from pye.interfaces.plugins.agent import PLUGIN
from pye.interfaces.runtime.plugin import Plugin, PluginApi


class AgentPlugin(Plugin):
    name: ClassVar[str] = PLUGIN

    def activate(self, api: PluginApi) -> None:
        from pye_core_plugins.agent.implementations.tools import TOOLS

        for tool in TOOLS:
            api.register_extension(tool)
