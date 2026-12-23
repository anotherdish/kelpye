"""Pickers over evil's marks and registers. evil's Service is looked up each
time, so these Pickers are listed only while evil is enabled, and nothing
here reads the system clipboard."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from kelpye_core_plugins.evil.interfaces import NORMAL, Evil
from kelpye_core_plugins.findandpick.interfaces import (
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    go_to,
    keys_field,
)
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.text.buffer import BufferId
from kelpye_core_plugins.findandpick.implementations.search import MAX_TEXT, clean
from kelpye_core_plugins.evil.interfaces.commands import evil_paste
from kelpye_core_plugins.findandpick.interfaces.commands import findandpick_marks, findandpick_registers


def evil(ctx: FindContext) -> Evil | None:
    try:
        return ctx.api.service(Evil, ctx.view)  # type: ignore[type-abstract]
    except ServiceUnavailable:
        return None


def _need(ctx: FindContext) -> Evil:
    service = evil(ctx)
    if service is None:
        raise ValueError("evil isn't enabled")
    return service


type MarkKey = tuple[str, BufferId]


@dataclass(frozen=True)
class MarksConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "delete"}})


class MarksPicker(Picker[MarkKey]):
    """The current Buffer's marks, then the global ones; ``delete`` removes them."""

    command = findandpick_marks
    short: ClassVar[str] = "marks"
    Config: ClassVar[type[PickerConfig]] = MarksConfig

    def available(self, ctx: FindContext) -> bool:
        return ctx.view is not None and evil(ctx) is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[MarkKey]]:
        for mark in _need(ctx).marks(ctx.need_view().buffer.id):
            buffer = ctx.api.buffers.get(mark.buffer)
            if buffer is None:
                continue
            text = buffer.text
            line = text.line(mark.position.line) if mark.position.line < text.line_count else ""
            yield Entry(clean(f"{mark.name}  {line.strip()[:MAX_TEXT]}"), (mark.name, mark.buffer),
                        detail=clean(f"{buffer.name}:{mark.position.line + 1}"), location=buffer.location,
                        line=mark.position.line, col=mark.position.col, text=clean(line[:MAX_TEXT]))

    def preview(self, entry: Entry[MarkKey], ctx: FindContext) -> Preview | None:
        buffer = ctx.api.buffers.get(entry.value[1])
        return Preview(buffer=buffer, line=entry.line) if buffer is not None else None

    async def act(self, action: str, entries: Sequence[Entry[MarkKey]], ctx: FindContext) -> bool:
        service = _need(ctx)
        if action == "delete":
            for e in entries:
                service.delete_mark(e.value[1], e.value[0])
            return True
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        for e in entries[-1:]:
            buffer = ctx.api.buffers.get(e.value[1])
            if buffer is not None:
                view = ctx.need_view()
                view.show(buffer)
                go_to(view, e.line, e.col)
        return False


@dataclass(frozen=True)
class RegistersConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "clear"}})


class RegistersPicker(Picker[str]):
    """Registers as evil stores them (never the clipboard's text); picking one
    pastes it after the cursor, ``clear`` empties it."""

    command = findandpick_registers
    short: ClassVar[str] = "registers"
    Config: ClassVar[type[PickerConfig]] = RegistersConfig

    def available(self, ctx: FindContext) -> bool:
        return evil(ctx) is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        for name, value in _need(ctx).registers().items():
            first = value.text.split("\n", 1)[0][:MAX_TEXT]
            yield Entry(clean(f'"{name}  {first}'), name, detail=f"{value.kind}, {value.origin} by {value.writer}")

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        service = evil(ctx)
        value = service.register(entry.value) if service is not None else None
        return Preview(text=value.text) if value is not None else None

    async def act(self, action: str, entries: Sequence[Entry[str]], ctx: FindContext) -> bool:
        service = _need(ctx)
        if action == "clear":
            for e in entries:
                service.clear_register(e.value)
            return True
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        for e in entries[-1:]:
            await ctx.api.commands.run(evil_paste.with_args(register=e.value), view=ctx.need_view())
        return False
