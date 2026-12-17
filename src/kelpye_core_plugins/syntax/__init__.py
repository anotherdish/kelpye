"""The ``syntax`` Plugin (``syntax/interfaces``): tree-sitter Grammars,
installed at runtime, verified, and listed with where each came from, and
syntax highlighting with them (``syntax/interfaces/highlight.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.syntax.interfaces import AGENT_LIST, CLEAN, INSTALL_COMMAND, LIST, PLUGIN
from kelpye_core_plugins.syntax.interfaces.highlight import AGENT_DESCRIBE, DESCRIBE


class SyntaxPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # Listing Grammars and describing a position read kelpye's state. Installing downloads and
    # later loads native code, and cleaning deletes the cache: prompt.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType({
        **dict.fromkeys((LIST, AGENT_LIST, DESCRIBE, AGENT_DESCRIBE), "allow"),
        INSTALL_COMMAND: "prompt",
        CLEAN: "prompt",
    })

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.syntax.implementations import grammars, highlight
        from kelpye_core_plugins.syntax.interfaces import SETTINGS
        from kelpye_core_plugins.syntax.interfaces.highlight import FACES
        from kelpye_core_plugins.syntax.interfaces.highlight import SETTINGS as HIGHLIGHT_SETTINGS

        for setting in (*SETTINGS, *HIGHLIGHT_SETTINGS, *FACES):
            api.declare_setting(setting)
        # the store, the Grammars Service, Commands, the Agent Tool, and installing at LoadEnded
        state = grammars.activate(api)
        highlight.activate(api, state)  # the Highlighting Service, its ViewDecorator, describe Command and Tool
