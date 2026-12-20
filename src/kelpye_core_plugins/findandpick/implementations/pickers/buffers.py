"""Pickers over open Buffers: buffers and lines."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.interfaces import (
    OPEN_ACTIONS,
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    go_to,
    keys_field,
)
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.findandpick.implementations.search import MAX_TEXT, clean


def _open(ctx: FindContext, action: str, buffer: Buffer) -> View:
    """Show ``buffer`` in ``ctx.view`` (``default``) or in a new View below
    (``split``) or beside it (``vsplit``)."""
    view = ctx.need_view()
    if action == "default" or ctx.command is None:
        view.show(buffer)
        return view
    side = Direction.DOWN if action == "split" else Direction.RIGHT
    return ctx.command.layout.open(buffer, beside=view, side=side)


@dataclass(frozen=True)
class BuffersConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "kill"}, INSERT: {"M-d": "kill"}})


class BuffersPicker(Picker[BufferId]):
    """Listed Buffers, most recently shown first and the current one last.
    ``kill`` closes the picked Buffers, asking first with their close reasons."""

    name: ClassVar[str] = "findandpick-buffers"
    short: ClassVar[str] = "buffers"
    description: ClassVar[str] = "Open Buffers; dd (normal) or M-d (insert) kills"
    Config: ClassVar[type[PickerConfig]] = BuffersConfig

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[BufferId]]:
        current = ctx.view.buffer if ctx.view is not None else None
        listed = list(ctx.api.buffers.all())
        for b in [b for b in listed if b is not current] + [b for b in listed if b is current]:
            where = str(b.location.path) if b.location is not None else ""
            detail = ("[+] " if b.modified else "") + where
            yield Entry(clean(b.name), b.id, detail=clean(detail), location=b.location)

    def preview(self, entry: Entry[BufferId], ctx: FindContext) -> Preview | None:
        buffer = ctx.api.buffers.get(entry.value)
        return Preview(buffer=buffer) if buffer is not None else None

    async def act(self, action: str, entries: Sequence[Entry[BufferId]], ctx: FindContext) -> bool:
        buffers = [b for e in entries if (b := ctx.api.buffers.get(e.value)) is not None]
        if action == "kill":
            for b in buffers:
                if reasons := await ctx.api.buffers.close_reasons(b):
                    if ctx.command is None or not await ctx.command.prompt.confirm(
                            f"{'; '.join(reasons)}. Close {b.name} anyway? "):
                        continue
                ctx.api.buffers.close(b)
            return True
        if action not in OPEN_ACTIONS:
            raise ValueError(f"{self.name} can't {action}")
        for b in buffers:
            _open(ctx, action, b)
        return False


class LinesPicker(Picker[int]):
    """The lines of the current Buffer; picking one moves the cursor there."""

    name: ClassVar[str] = "findandpick-lines"
    short: ClassVar[str] = "lines"
    description: ClassVar[str] = "Lines of the current Buffer"

    def available(self, ctx: FindContext) -> bool:
        return ctx.view is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[int]]:
        buffer = ctx.need_view().buffer
        text = buffer.text
        for i in range(min(text.line_count, ctx.options.max_results)):
            line = text.line(i)
            if not line.strip():
                continue
            shown = clean(line[:MAX_TEXT])
            yield Entry(shown, i, detail=str(i + 1), location=buffer.location, line=i,
                        col=len(line) - len(line.lstrip()), text=shown)

    def preview(self, entry: Entry[int], ctx: FindContext) -> Preview | None:
        return Preview(buffer=ctx.need_view().buffer, line=entry.line)

    async def act(self, action: str, entries: Sequence[Entry[int]], ctx: FindContext) -> bool:
        if action not in OPEN_ACTIONS:
            raise ValueError(f"{self.name} can't {action}")
        if entries:
            entry = entries[-1]
            view = ctx.need_view()
            if action != "default" and ctx.command is not None:
                side = Direction.DOWN if action == "split" else Direction.RIGHT
                view = ctx.command.layout.split(view, side)
            go_to(view, entry.line, entry.col)
        return False
