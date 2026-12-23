"""The ``llmcontext`` Plugin: assembles the LLM Context, the editor state
sent to an LLM with one question (``llmcontext/interfaces``).

``llmcontext-show`` shows what a build sent and why;
``llmcontext-sources-show`` lists the sources at the View. Agents get
the context built for themselves with ``agent-llmcontext-get``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.llmcontext.interfaces import AGENT_GET, PLUGIN


class LLMContextPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # The tool returns only what the session's other Permissions already let it read.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({Tool(AGENT_GET): "allow"})

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.llmcontext.implementations import commands, sources
        from kelpye_core_plugins.llmcontext.implementations.builder import Builder
        from kelpye_core_plugins.llmcontext.implementations.redact import GitleaksRedactor
        from kelpye_core_plugins.llmcontext.implementations.tools import TOOLS
        from kelpye_core_plugins.llmcontext.implementations.trail import Trail
        from kelpye_core_plugins.llmcontext.interfaces import REDACT_OFF, SETTINGS
        from kelpye_core_plugins.llmcontext.interfaces.redact import Redactor
        from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.provide(Redactor, GitleaksRedactor(lambda: api.settings.get(REDACT_OFF)))
        api.provide(LLMContextBuilder, Builder(api))
        sources.register(api, Trail(api))
        commands.register(api)
        for tool in TOOLS:
            api.register_extension(tool)


__all__ = ["LLMContextPlugin"]
