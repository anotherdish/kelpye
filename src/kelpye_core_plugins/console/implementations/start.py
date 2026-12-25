"""Where a Console starts (``ConsoleStart``)."""

from __future__ import annotations

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.console.interfaces import START, ConsoleStart, StartIn


class Start(ConsoleStart):
    def __init__(self, api: PluginApi) -> None:
        self._api = api

    async def root(self, view: View | None, host: HostId | None = None) -> Location:
        client = self._api.client_for(view) if view is not None else None
        if view is not None and view.prompt and client is not None:
            view = client.layout.recent_view()
        follow = view.buffer if view is not None and self._api.settings.get(START) is StartIn.EFFECTIVE else None
        return (await self._api.workspaces.working_root(client, host, buffer=follow))[0]
