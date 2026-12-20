"""The Buffers the user went to lately: every View switch or focus the user
caused, newest first, distinct, closed Buffers dropped."""

from __future__ import annotations

from collections.abc import Sequence

from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, ViewFocused, ViewSwitched
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import BufferId

USER = "user"
KEEP = 64
"""Buffers remembered; ``llmcontext.trail_length`` says how many are sent."""


class Trail:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._buffers: list[BufferId] = []  # newest first
        api.subscribe(ViewSwitched, self._switched)
        api.subscribe(ViewFocused, self._focused)
        api.subscribe(BufferClosed, lambda r: self._drop(r.event.buffer))

    def recent(self) -> Sequence[BufferId]:
        """Newest first."""
        return tuple(self._buffers)

    def _push(self, buffer: BufferId) -> None:
        self._drop(buffer)
        self._buffers.insert(0, buffer)
        del self._buffers[KEEP:]

    def _drop(self, buffer: BufferId) -> None:
        if buffer in self._buffers:
            self._buffers.remove(buffer)

    def _switched(self, r: EventRecord[ViewSwitched]) -> None:
        if r.source == USER:
            self._push(r.event.buffer)

    def _focused(self, r: EventRecord[ViewFocused]) -> None:
        view = self.api.view(r.event.view)
        if r.source == USER and view is not None:
            self._push(view.buffer.id)
