"""The ``agent`` Plugin: the built-in Agent Tools (``plugins/agent.py``),
through which an Agent Session reads and drives kelpye. Each tool is an
``AgentTool`` Extension named ``agent-<tool>``; turn one off with its
``enabled`` Setting, e.g. ``agent-keys-send.enabled``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.agent.interfaces import BUILTIN_TOOLS, PLUGIN, READ_CLIPBOARD


class AgentPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # Reading kelpye's state, and the two transports, whose Commands are checked as their own
    # Permissions. agent-read-clipboard reads your system clipboard: prompt.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({
        **{Tool(name): "allow" for name in BUILTIN_TOOLS - {READ_CLIPBOARD}},
        Tool(READ_CLIPBOARD): "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.agent.implementations import requests, tools

        for tool in (*tools.TOOLS, *requests.TOOLS):
            api.register_extension(tool)
