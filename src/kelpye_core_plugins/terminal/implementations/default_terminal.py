"""The default terminals: one per Workspace, placed by ``ConsolePlacement``."""

from __future__ import annotations

import asyncio

from kelpye.interfaces.hosts.location import Location, where
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.view import Region, View
from kelpye_core_plugins.console.interfaces import START, ConsolePlacement, ConsoleStart, StartIn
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
        self._opening: dict[tuple[int, Location], asyncio.Future[str]] = {}  # per Layout and root: ``_another`` running

    def _all(self) -> list[Session]:
        """Those whose Buffer is open."""
        return [s for s in self._terms.sessions.values()
                if s.default_for is not None and self._api.buffers.get(s.buffer.id) is not None]

    def _focused(self, ctx: CommandContext) -> View | None:
        """The View the user is in: from the prompt, the one it acts in (MAIN's recent View); None
        without a Client or when an Agent Session runs it."""
        if not ctx.has_client or AGENT.get() is not None:
            return None
        view = ctx.view
        return ctx.layout.recent_view() if view.prompt else view

    async def _root(self, ctx: CommandContext, here: Session | None) -> Location:
        """Where a Console would start; from a default terminal under ``console.start = effective``,
        that one's root, wherever its shell went since."""
        if here is not None and here.default_for is not None and self._api.settings.get(START) is StartIn.EFFECTIVE:
            return here.default_for
        return await self._api.service(ConsoleStart).root(ctx.view if ctx.has_client else None)

    async def go(self, ctx: CommandContext) -> str:
        focused = self._focused(ctx)
        here = self._terms.of(focused.buffer) if focused is not None else None
        root = await self._root(ctx, here)
        if focused is not None and here is not None and here.default_for == root and here.state != "ended":
            return await self._another(ctx, focused, root)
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

    async def _another(self, ctx: CommandContext, default: View, root: Location) -> str:
        """Run from ``root``'s own live default terminal: an ordinary terminal at ``root`` in the main
        area, beside ``default`` when that is there, which stays where it is. A run while one is
        still starting in this Layout returns that one's name."""
        key = (id(ctx.layout), root)
        if (pending := self._opening.get(key)) is not None:
            return await asyncio.shield(pending)
        done: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._opening[key] = done
        try:
            name = await self._open_another(ctx, default, root)
        except asyncio.CancelledError:
            done.cancel()
            raise
        except Exception as e:
            done.set_exception(e)
            done.exception()  # retrieved, so no warning when nobody else waited
            raise
        else:
            done.set_result(name)
            return name
        finally:
            del self._opening[key]

    async def _open_another(self, ctx: CommandContext, default: View, root: Location) -> str:
        layout = ctx.layout
        in_main = layout.region_of(default) is Region.MAIN
        target = default if in_main else layout.recent_view()
        size = (target.width, target.height) if target.width > 0 and target.height > 0 else None
        s = await self._terms.start(root, AGENT.get(), size)
        try:
            shown = layout.place(s.buffer, "right" if in_main else "replace", beside=target)
        except BaseException:
            self._api.buffers.close(s.buffer)
            raise
        self._terms.sync(shown)
        return s.buffer.name
