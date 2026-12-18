"""Each Client's float of toasts, kept in step with its live notifications.

The Plugin keeps one unlisted ``TOASTS`` Buffer per Client and its last
drawn ``Stack`` (for faces and clicks); the float is found again through
its Buffer (``Layout.float``).
"""

from __future__ import annotations

from collections.abc import Iterable

from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.decoration import Decoration, OriginLabel, Span
from kelpye.interfaces.ui.notification import NotificationId
from kelpye.interfaces.ui.view import AtCorner, View
from kelpye_core_plugins.notify.implementations.render import Stack, render
from kelpye_core_plugins.notify.interfaces import CORNER, MAX_LINES, MAX_VISIBLE, TOASTS, WIDTH

BUFFER_NAME = "*toasts*"


class Toasts:
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._buffers: dict[ClientId, Buffer] = {}
        self._stacks: dict[BufferId, Stack] = {}

    def sync(self, client: ClientId | None = None) -> None:
        """Redraw ``client``'s toasts, or every Client's."""
        for c in self._api.clients():
            if client is None or c.client_id == client:
                self._sync(c)

    def detached(self, client: ClientId) -> None:
        self._close(client)

    def _sync(self, client: ClientContext) -> None:
        api = self._api
        cid = client.client_id
        corner = api.settings.get(CORNER)
        width = api.settings.get(WIDTH)
        with api.span("notify.render") as span:
            stack = render(api.notifications.history(live=True, client=cid), corner=corner,
                           max_visible=api.settings.get(MAX_VISIBLE), width=width,
                           max_lines=api.settings.get(MAX_LINES))
            span.set("rows", len(stack.ids))
        if not stack.ids:
            self._close(cid)
            return
        b = self._buffer(cid)
        self._stacks[b.id] = stack
        last = b.text.line_count - 1
        b.apply([TextEdit(Range(Position(0, 0), Position(last, len(b.text.line(last)))), stack.text)])
        client.layout.float(b, AtCorner(corner), max_width=width, face="notify")

    def _buffer(self, client: ClientId) -> Buffer:
        b = self._buffers.get(client)
        if b is None or self._api.buffers.get(b.id) is not b:
            b = self._buffers[client] = self._api.buffers.create(BUFFER_NAME, type=TOASTS, listed=False,
                                                                  read_only=True)
        return b

    def _close(self, client: ClientId) -> None:
        b = self._buffers.pop(client, None)
        if b is None:
            return
        self._stacks.pop(b.id, None)
        if self._api.buffers.get(b.id) is b:
            self._api.buffers.close(b)  # closes its float too

    def at(self, view: View, row: int) -> NotificationId | None:
        """The notification drawn at ``row`` of a toasts View."""
        stack = self._stacks.get(view.buffer.id)
        return stack.ids.get(row) if stack is not None else None

    def decorate(self, view: View, first: int, last: int) -> Iterable[Decoration]:
        stack = self._stacks.get(view.buffer.id)
        if stack is None:
            return ()
        spans: list[Decoration] = [Span(Range(Position(s.row, s.start), Position(s.row, s.end)), face)
                                   for s in stack.styled if first <= s.row <= last for face in s.faces]
        labels = [OriginLabel(Position(row, 0), id) for row, id in stack.origins.items() if first <= row <= last]
        return [*spans, *labels]
