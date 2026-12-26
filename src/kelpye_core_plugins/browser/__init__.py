"""The ``browser`` Plugin (``browser/interfaces``): opens the user's browser,
and offers it to the agents kelpye launches once the user turns that on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.runtime.requirement import GlobalSettings, Requirement
from kelpye_core_plugins.browser.interfaces import PLUGIN
from kelpye_core_plugins.browser.interfaces.commands import browser_open, browser_show, browser_start


class BrowserPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # browser-open can send what an agent knows to any site, as you, so it asks.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        {browser_start: "allow", browser_show: "allow", browser_open: "prompt"})

    @classmethod
    def requirements(cls, settings: GlobalSettings) -> Sequence[Requirement]:
        from kelpye_core_plugins.browser.implementations import desktop
        from kelpye_core_plugins.browser.interfaces import DEFAULT, MCP, PLAYWRIGHT, BrowserChoice

        wanted = settings.get(MCP) and desktop.browser(settings.get(DEFAULT)).kind is BrowserChoice.CHROME
        return (PLAYWRIGHT,) if wanted else ()

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.runtime.agent_sessions import McpOffer
        from kelpye_core_plugins.browser.implementations import access, commands
        from kelpye_core_plugins.browser.interfaces import CONSEQUENCE, MCP, MCP_SERVER, SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.offer_mcp_server(McpOffer(MCP_SERVER, MCP, CONSEQUENCE, lambda: access.server(api)))
        commands.register(api)
