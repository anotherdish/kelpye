"""The default terminal: one per core, placed by what each Client's main area shows."""

from __future__ import annotations

import asyncio

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import EventRecord, ViewCreated, ViewSwitched
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye.interfaces.ui.view import Layout, Region, View
from kelpye_core_plugins.terminal.implementations.session import AGENT, Session
from kelpye_core_plugins.terminal.implementations.terminals import Terminals

NAME = "*default-terminal*"


def _has_content(buffer: Buffer) -> bool:
    return buffer.text.line_count > 1 or bool(buffer.text.line(0))


def _is_text(buffer: Buffer) -> bool:
    """A file, or text being written: not generated reports, nor an untouched ``*scratch*``."""
    return buffer.type.is_a(TEXT) and (buffer.location is not None or (not buffer.read_only and _has_content(buffer)))


def _is_blank(buffer: Buffer) -> bool:
    return (buffer.type.is_a(TEXT) and buffer.location is None and not buffer.read_only
            and not _has_content(buffer))


class DefaultTerminal:
    def __init__(self, api: PluginApi, terms: Terminals) -> None:
        self._api = api
        self._terms = terms
        self._session: Session | None = None
        self._starting = asyncio.Lock()

    def _main(self, layout: Layout) -> list[View]:
        """The main area's Views, tab bars and the like aside."""
        return [v for v in layout.views()
                if layout.region_of(v) is Region.MAIN and self._api.settings.get(FOCUSABLE, v)]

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
            self._terms.sync(self._place(ctx.layout, s.buffer))
        return s.buffer.name

    def _place(self, layout: Layout, buffer: Buffer) -> View:
        shown = [v for v in layout.views() if v.buffer is buffer]
        main = self._main(layout)
        docked = bool(shown) and all(layout.region_of(v) is Region.BOTTOM for v in shown)
        if shown and not (docked and all(_is_blank(v.buffer) for v in main)):
            return layout.show_buffer(buffer)
        if not shown and any(_is_text(v.buffer) for v in main):
            return layout.open(buffer, region=Region.BOTTOM)
        view = layout.recent_view()
        view.show(buffer)
        layout.focus(view)
        for v in shown:
            layout.close(v)
        return view

    def on_shown(self, r: EventRecord[ViewCreated] | EventRecord[ViewSwitched]) -> None:
        """Text appeared in a main area: the default terminal there gives way to it."""
        s, view = self._open(), self._api.view(r.event.view)
        client = self._api.client_for(view) if view is not None else None
        if s is None or view is None or client is None:
            return
        layout = client.layout
        if view not in self._main(layout) or not _is_text(view.buffer):
            return
        shown = [v for v in layout.views() if v.buffer is s.buffer]
        for v in shown:
            if layout.region_of(v) is Region.MAIN:
                layout.move_to_region(v, Region.BOTTOM)
        if not shown and isinstance(r.event, ViewSwitched) and r.event.previous == s.buffer.id:
            self._terms.sync(layout.open(s.buffer, region=Region.BOTTOM, focus=False))
