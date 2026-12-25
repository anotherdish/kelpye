"""The default terminals: one per Workspace, placed by ``ConsolePlacement``."""

from __future__ import annotations

import asyncio

from kelpye.interfaces.hosts.location import Location, where
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.console.interfaces import ConsolePlacement, ConsoleStart
from kelpye_core_plugins.terminal.implementations import policy
from kelpye_core_plugins.terminal.implementations.session import AGENT, Session
from kelpye_core_plugins.terminal.implementations.terminals import Terminals


def name_of(root: Location) -> str:
    """The Buffer's name; ``root`` is a directory's own name, so untrusted."""
    return f"default-terminal: {policy.display(where(root), 1024)}"


class DefaultTerminals:
    def __init__(self, api: PluginApi, terms: Terminals) -> None:
        self._api = api
        self._terms = terms
        self._starting: dict[Location, asyncio.Lock] = {}  # per root, so a slow Host holds up only its own

    def _all(self) -> list[Session]:
        """Those whose Buffer is open."""
        return [s for s in self._terms.sessions.values()
                if s.default_for is not None and self._api.buffers.get(s.buffer.id) is not None]

    async def _root(self, ctx: CommandContext) -> Location:
        """That of the default terminal ``ctx`` runs in, wherever its shell went since, else where a Console starts."""
        view = ctx.view if ctx.has_client else None
        here = self._terms.of(view.buffer) if view is not None else None
        if here is not None and here.default_for is not None:
            return here.default_for
        return await self._api.service(ConsoleStart).root(view)

    async def go(self, ctx: CommandContext) -> str:
        root = await self._root(ctx)
        async with self._starting.setdefault(root, asyncio.Lock()):
            s = next((s for s in self._all() if s.default_for == root), None)
            if s is None:
                view = ctx.view if ctx.has_client else None
                size = (view.width, view.height) if view is not None and view.width > 0 and view.height > 0 else None
                s = await self._terms.start(root, AGENT.get(), size, name_of(root), default=True)
            elif s.state == "ended":
                await self._terms.restart(s, root.path)
        if ctx.has_client:
            others = [o.buffer for o in self._all() if o is not s]
            self._terms.sync(self._api.service(ConsolePlacement).show(ctx.layout, s.buffer, instead_of=others))
        return s.buffer.name
