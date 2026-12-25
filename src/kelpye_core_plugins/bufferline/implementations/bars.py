"""The bar: one ``BUFFERLINE`` View at the top of each Client's main area
(``Region.MAIN``), kept in step with the strip and drawn by a View decorator
each Frame.

Everything here is pull-based: tab states are read from the Layouts when a
Frame is built. The only state kept is what Layouts can't say: each
Client's ``shown`` flag and most recently active View in MAIN, the Client
picking, and each bar's last drawn row (for clicks and pick letters).
"""

from __future__ import annotations

from collections.abc import Iterable

from kelpye.interfaces.core_settings import DEDICATED, FOCUSABLE, WRAP
from kelpye_core_plugins.bufferline.interfaces import AUTO_HIDE, BUFFERLINE, TabState
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.decoration import Decoration, VirtualText
from kelpye.interfaces.ui.view import Direction, Flex, Region, View, ViewId, Wrap
from kelpye_core_plugins.bufferline.implementations.strip import Drawn, Strip, TabCell, draw, tab_cells

BAR_NAME = "*bufferline*"


class Bars:
    def __init__(self, api: PluginApi, strip: Strip) -> None:
        self._api = api
        self.strip = strip
        # Bars are opened and configured by this sub-owner, whoever's run
        # caused the sync (an Agent Session may toggle; it may not configure).
        self._owner: ChildRegistrar = api.child("bars")
        self._buffer: Buffer | None = None
        self.shown: dict[ClientId, bool] = {}
        self.picking: set[ClientId] = set()
        self.drawn: dict[ViewId, Drawn] = {}
        self._recent: dict[ClientId, ViewId] = {}  # most recently active View in MAIN
        # The active tab of the most recently active Client, as of the Events
        # delivered so far, for bufferline.insert = "after-current".
        self._current_view: ViewId | None = None
        self.current: BufferId | None = None
        active = api.active_client()
        if active is not None:
            view = self.tree_active(active)
            self._current_view, self.current = view.id, view.buffer.id

    # --- reading Layouts ------------------------------------------------------------

    @staticmethod
    def bars(client: ClientContext) -> list[View]:
        return [v for v in client.layout.views() if v.buffer.type == BUFFERLINE]

    def bar(self, client: ClientContext) -> View | None:
        found = self.bars(client)
        return found[0] if found else None

    @staticmethod
    def main_views(client: ClientContext) -> list[View]:
        """The Client's Views in MAIN, its bar left out."""
        layout = client.layout
        return [v for v in layout.views() if layout.region_of(v) is Region.MAIN and v.buffer.type != BUFFERLINE]

    def tree_active(self, client: ClientContext) -> View:
        """The Client's active View if it is in MAIN, else its most recently
        active View there."""
        layout = client.layout
        tree = self.main_views(client)
        active = layout.active
        if any(v.id == active.id for v in tree):
            return active
        recent = self._recent.get(client.client_id)
        return next((v for v in tree if v.id == recent), tree[0] if tree else active)

    def states(self, client: ClientContext | None) -> dict[BufferId, TabState]:
        """Buffers shown in the Client's tree: ``active`` or ``visible``."""
        if client is None:
            return {}
        out: dict[BufferId, TabState] = {
            v.buffer.id: "visible" for v in client.layout.views() if v.buffer.type != BUFFERLINE
        }
        out[self.tree_active(client).buffer.id] = "active"
        return out

    def cells(self, client: ClientContext | None) -> list[TabCell]:
        states = self.states(client)
        return tab_cells(self.strip.tabs(), lambda b: states.get(b.id, "hidden"))

    def is_shown(self, client: ClientContext | None) -> bool:
        return client is not None and self.shown.get(client.client_id, True)

    # --- events -------------------------------------------------------------------------

    def focused(self, view_id: ViewId) -> None:
        view = self._api.view(view_id)
        client = self._api.client_for(view) if view is not None else None
        if view is None or client is None or view.buffer.type == BUFFERLINE:
            return
        if any(v.id == view_id for v in self.main_views(client)):
            self._recent[client.client_id] = view_id
            self._current_view, self.current = view_id, view.buffer.id

    def switched(self, view_id: ViewId, buffer: BufferId) -> None:
        if view_id == self._current_view:
            self.current = buffer

    def view_closed(self, view_id: ViewId) -> None:
        self.drawn.pop(view_id, None)
        self.sync()

    def detached(self, client: ClientId) -> None:
        self.shown.pop(client, None)
        self._recent.pop(client, None)
        self.picking.discard(client)

    # --- keeping the bar in step ---------------------------------------------------------

    def sync(self) -> None:
        """Give every Client exactly one bar while it wants one, else none."""
        hide = self._api.settings.get(AUTO_HIDE) and len(self.strip.tabs()) <= 1
        with self._owner.acting():
            for client in self._api.clients():
                self._sync(client, self.is_shown(client) and not hide)

    def _sync(self, client: ClientContext, want: bool) -> None:
        found = self.bars(client)
        keep = found[:1] if want else []
        for v in found[len(keep):]:
            client.layout.close(v)
        if want and not keep:
            view = client.layout.open(self._bar_buffer(), beside=None, side=Direction.UP, size=Flex.fixed(1),
                                      focus=False)
            scoped = self._owner.in_scope(view)
            scoped.values.set(FOCUSABLE, False)
            scoped.values.set(DEDICATED, True)
            scoped.values.set(WRAP, Wrap.OFF)  # one row of tabs, no wrap column

    def _bar_buffer(self) -> Buffer:
        b = self._buffer
        if b is None or self._api.buffers.get(b.id) is not b:
            b = self._buffer = self._api.buffers.create(BAR_NAME, type=BUFFERLINE, listed=False, read_only=True)
        return b

    # --- drawing ---------------------------------------------------------------------------

    def decorate(self, view: View, first: int, last: int) -> Iterable[Decoration]:
        if first > 0:
            return ()
        client = self._api.client_for(view)
        with self._api.span("bufferline.render") as span:
            cells = self.cells(client)
            picking = client is not None and client.client_id in self.picking
            drawn = draw(cells, view.width, picking=picking)
            span.set("tabs", len(cells))
            span.set("hits", len(drawn.hits))
        self.drawn[view.id] = drawn
        return (VirtualText(Position(0, 0), drawn.runs),)
