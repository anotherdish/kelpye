"""The default terminal: one per core, placed by ``ConsolePlacement``."""

from __future__ import annotations

import asyncio

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.console.interfaces import ConsolePlacement
from kelpye_core_plugins.terminal.implementations.session import AGENT, Session
from kelpye_core_plugins.terminal.implementations.terminals import Terminals

NAME = "*default-terminal*"


class DefaultTerminal:
    def __init__(self, api: PluginApi, terms: Terminals) -> None:
        self._api = api
        self._terms = terms
        self._session: Session | None = None
        self._starting = asyncio.Lock()

    def _open(self) -> Session | None:
        """The default terminal, unless its Buffer was closed."""
        s = self._session
        return s if s is not None and self._terms.of(s.buffer) is s else None

    async def go(self, ctx: CommandContext) -> str:
        async with self._starting:
            s = self._open()
            if s is None:
                root, _ = await self._api.workspaces.working_root(ctx if ctx.has_client else None, None)
                view = ctx.view if ctx.has_client else None
                size = (view.width, view.height) if view is not None and view.width > 0 and view.height > 0 else None
                s = self._session = await self._terms.start(root.host, root.path, AGENT.get(), size, NAME)
            elif s.state == "ended":
                await self._terms.restart(s)
        if ctx.has_client:
            self._terms.sync(self._api.service(ConsolePlacement).show(ctx.layout, s.buffer))
        return s.buffer.name
