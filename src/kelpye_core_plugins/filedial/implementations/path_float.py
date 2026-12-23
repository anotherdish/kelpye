"""The float a path is edited in. It is a ``MOVE_PATH`` Buffer, so evil
treats it as a prompt's one line; ``filedial--move-finish`` accepts or cancels it."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import EventRecord, ViewClosed
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import AtCenter, View, ViewId
from kelpye_core_plugins.filedial.interfaces import MOVE_PATH

WIDTH = 0.8


class PathFloat:
    def __init__(self, ctx: CommandContext, view: View) -> None:
        self._ctx = ctx
        self.view = view
        self._closed = False
        self._answer: asyncio.Future[str | None] | None = None

    async def read(self) -> str | None:
        """The path once accepted; None once cancelled or closed."""
        if self._closed:
            return None
        self._answer = asyncio.get_running_loop().create_future()
        return await self._ctx.wait_for_user(self._answer)

    def finish(self, accept: bool) -> None:
        if self._answer is not None and not self._answer.done():
            self._answer.set_result(str(self.view.buffer.text) if accept else None)

    def closed(self) -> None:
        self._closed = True
        self.finish(False)


class PathFloats:
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._open: dict[ViewId, PathFloat] = {}
        api.subscribe(ViewClosed, self._on_closed)

    @contextmanager
    def edit(self, ctx: CommandContext, path: str, col: int) -> Generator[PathFloat]:
        """Float ``path``, the cursor at ``col``, until the block ends."""
        buffer = self._api.buffers.create("*move to*", type=MOVE_PATH, text=path, listed=False)
        try:
            view = ctx.layout.float(buffer, AtCenter(), width=WIDTH, focus=True)
            view.select(SelectionSet.cursor(Position(0, col)))
            self._open[view.id] = shown = PathFloat(ctx, view)
            try:
                yield shown
            finally:
                self._open.pop(view.id, None)
        finally:
            self._api.buffers.close(buffer)

    def finish(self, view: View, accept: bool) -> None:
        shown = self._open.get(view.id)
        if shown is None:
            raise ValueError("no path is being edited here")
        shown.finish(accept)

    def _on_closed(self, record: EventRecord[ViewClosed]) -> None:
        shown = self._open.get(record.event.view)
        if shown is not None:
            shown.closed()
