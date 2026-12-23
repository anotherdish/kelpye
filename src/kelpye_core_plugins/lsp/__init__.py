"""The ``lsp`` Plugin: language servers as Providers of the ``lang``
Requests (``lsp/interfaces/__init__.py``), and, as the Provider ``lsp``,
of ``ProviderGaps``: why a Buffer's servers aren't answering, and of
``WorkspaceTooling``: its clients, for ``workspaces-show`` and
``buffer-workspace-describe``."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import LANG
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lsp.interfaces import AGENT_LSP_SERVERS, PLUGIN
from kelpye_core_plugins.lsp.interfaces.commands import lsp_restart, lsp_servers_show


class LspPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (LangPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (KeyOffer(LANG, KeyBind("I", lsp_servers_show), KeyBind("R", lsp_restart)),)
    # Listing servers only reads; starting, stopping and restarting run programs, so they prompt.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        dict.fromkeys((lsp_servers_show, Tool(AGENT_LSP_SERVERS)), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye_core_plugins.lsp.implementations import commands
        from kelpye_core_plugins.lsp.implementations.clients import LspClients
        from kelpye_core_plugins.lsp.implementations.features import (
            actions,
            apply_edit,
            completion,
            diagnostics,
            file_moves,
            format,
            hover,
            navigation,
            rename,
            symbols,
        )
        from kelpye_core_plugins.lsp.implementations.features.base import family_feature
        from kelpye_core_plugins.lsp.implementations.gaps import gaps, tooling
        from kelpye_core_plugins.lsp.implementations.tools import ServersTool
        from kelpye_core_plugins.lsp.interfaces import ALL_SETTINGS
        from kelpye_core_plugins.lsp.interfaces.client import Clients

        for setting in ALL_SETTINGS:
            api.declare_setting(setting)
        clients = LspClients(api)
        api.provide(Clients, clients)
        commands.register(api, clients)
        for family in (hover.FAMILY, navigation.FAMILY, symbols.FAMILY, rename.FAMILY, actions.FAMILY,
                       format.FAMILY, completion.FAMILY):
            clients.add_feature(family_feature(api, family))
        clients.add_feature(diagnostics.feature(api))
        clients.add_feature(apply_edit.feature(api))
        clients.add_feature(file_moves.feature(api))
        api.register_extension(ServersTool)
        api.add_provider(PLUGIN, gaps(api, clients), tooling(clients))
