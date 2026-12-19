"""Pointer policy for one Client: what a mouse event does besides being a
mouse key (``Session._mouse``). A mouse-1 press focuses the focusable View
it hits, then runs as its key there (click-through). Each button's drags
and release go to the View its press hit, until the release.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kelpye.interfaces.ui.client import Mouse, MouseKind

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.view import ViewImpl

FOCUS_BUTTON = 1


class Pointer:
    def __init__(self, client: ClientState) -> None:
        self._client = client
        self._grabs: dict[int, ViewImpl | None] = {}  # button -> the View its press hit

    def route(self, m: Mouse, hit: ViewImpl | None) -> ViewImpl | None:
        """The View ``m`` goes to, given the View under it (``hit``). A drag or
        release goes to its button's press View, or nowhere once that View
        has left the Layout or if the press hit none."""
        if m.kind is MouseKind.PRESS:
            self._grabs[m.button] = hit
            if m.button == FOCUS_BUTTON and hit is not None:
                self._focus(hit)
            return hit
        if m.kind in (MouseKind.DRAG, MouseKind.RELEASE) and m.button in self._grabs:
            grabbed = self._grabs.pop(m.button) if m.kind is MouseKind.RELEASE else self._grabs[m.button]
            return grabbed if grabbed is not None and self._client.layout.contains(grabbed) else None
        return hit

    def _focus(self, view: ViewImpl) -> None:
        layout = self._client.layout
        if view is layout.active or not layout.contains(view) or not view.focusable:
            return
        with self._client.core.tracer.span("pointer.focus", owner="core"):
            layout.focus(view)
