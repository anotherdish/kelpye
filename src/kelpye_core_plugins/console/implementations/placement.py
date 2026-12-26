"""Where Consoles that share the main area with files go (``ConsolePlacement``)."""

from __future__ import annotations

from collections.abc import Collection

from kelpye.interfaces.core_settings import DEDICATED, FOCUSABLE
from kelpye.interfaces.runtime.events import EventRecord, ViewCreated, ViewSwitched
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.console import end_of
from kelpye.interfaces.ui.view import Layout, Region, View
from kelpye_core_plugins.console.interfaces import ConsolePlacement


def _has_content(buffer: Buffer) -> bool:
    return buffer.text.line_count > 1 or bool(buffer.text.line(0))


def _is_text(buffer: Buffer) -> bool:
    """A file, or text being written: not generated reports, nor an untouched ``*scratch*``."""
    return buffer.type.is_a(TEXT) and (buffer.location is not None or (not buffer.read_only and _has_content(buffer)))


def _is_blank(buffer: Buffer) -> bool:
    return (buffer.type.is_a(TEXT) and buffer.location is None and not buffer.read_only
            and not _has_content(buffer))


class Placement(ConsolePlacement):
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._placed: set[BufferId] = set()

    def _main(self, layout: Layout) -> list[View]:
        """The main area's Views, tab bars and the like aside."""
        return [v for v in layout.views()
                if layout.region_of(v) is Region.MAIN and self._api.settings.get(FOCUSABLE, v)]

    def _replaceable(self, layout: Layout, buffers: Collection[Buffer]) -> View | None:
        """The View showing one of ``buffers`` to show another in: the active one, else the first."""
        ids = {b.id for b in buffers}
        found = [v for v in layout.views() if v.buffer.id in ids and not self._api.settings.get(DEDICATED, v)]
        return layout.active if layout.active in found else next(iter(found), None)

    def show(self, layout: Layout, buffer: Buffer, *, instead_of: Collection[Buffer] = ()) -> View:
        self._placed = {b for b in self._placed if self._api.buffers.get(b) is not None} | {buffer.id}
        shown = [v for v in layout.views() if v.buffer is buffer]
        if not shown and (replaced := self._replaceable(layout, instead_of)) is not None:
            replaced.show(buffer)
            shown = [replaced]
        main = self._main(layout)
        if shown:
            docked = all(layout.region_of(v) is Region.BOTTOM for v in shown)
            if not (docked and all(_is_blank(v.buffer) or v.buffer.id in self._placed for v in main)):
                return layout.show_buffer(buffer)
        elif any(_is_text(v.buffer) for v in main):
            return layout.open(buffer, region=Region.BOTTOM)
        view = layout.recent_view()
        view.show(buffer)
        layout.focus(view)
        for v in shown:
            layout.close(v)
        return view

    def adopt(self, buffer: Buffer) -> None:
        self._placed.add(buffer.id)

    def on_shown(self, r: EventRecord[ViewCreated] | EventRecord[ViewSwitched]) -> None:
        """Text appeared in a main area: the Consoles there give way to it."""
        view = self._api.view(r.event.view)
        client = self._api.client_for(view) if view is not None else None
        if view is None or client is None:
            return
        layout = client.layout
        main = self._main(layout)
        if view not in main or not _is_text(view.buffer):
            return
        for v in main:
            if v.buffer.id in self._placed:
                layout.move_to_region(v, Region.BOTTOM)
        if isinstance(r.event, ViewSwitched) and r.event.previous in self._placed:
            by = self._api.buffers.get(r.event.buffer)  # the View may have switched again since
            if by is not None and _is_text(by):
                self._dock_replaced(layout, r.event.previous)

    def _dock_replaced(self, layout: Layout, id: BufferId) -> None:
        buffer = self._api.buffers.get(id)  # None: the text shows because the Console closed
        if buffer is None or any(v.buffer is buffer for v in layout.views()):
            return
        view = layout.open(buffer, region=Region.BOTTOM, focus=False)
        end = end_of(buffer.text)
        view.select(SelectionSet.cursor(end))
        view.reveal(end)
