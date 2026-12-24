"""Exported results: a read-only Buffer of ``path:line:col: text`` lines
(``C-q`` in a picker), and moving through them with ``findandpick-result-goto``
(``RET``/``gf`` in that Buffer, ``]q``/``[q`` from any View while an export
is live, as keys of the ``RESULTS`` Activity).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, ClassVar

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.ui.keymap import ANY_STATE
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.findandpick.interfaces import (
    RESULTS,
    Entry,
    KeyTable,
    ResultMove,
    Results,
    bind_keys,
    go_to,
    keys_field,
)
from kelpye.interfaces.runtime.activity import ActivityRun
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import BufferClosed, EventRecord
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.findandpick.interfaces.commands import findandpick_result_goto

MAX_NAME_QUERY = 40


def export_line(entry: Entry[Any], root: PurePosixPath) -> str:
    """``path:line:col: text`` (1-based) for an Entry with a line, the path for
    one without, the label for one with no location. Paths under ``root``
    are relative to it."""
    if entry.location is None:
        return entry.label.replace("\n", " ")
    path = entry.location.path
    shown = path.relative_to(root) if path.is_relative_to(root) and path != root else path
    if entry.line is None:
        return str(shown)
    text = (entry.text or entry.label).replace("\n", " ")
    return f"{shown}:{entry.line + 1}:{(entry.col or 0) + 1}: {text}"


@dataclass(frozen=True)
class ExportConfig:
    keys: KeyTable = keys_field({ANY_STATE: {"RET": "goto"}, NORMAL: {"g f": "goto"}})


class ExportKeys(Extension):
    """The keys of an exported results Buffer, bound as
    ``findandpick-result-goto action=<action>`` (``goto``, ``next``, ``previous``)."""

    name: ClassVar[str] = "findandpick-export"
    Config: ClassVar[type] = ExportConfig

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        bind_keys(registrar, self.config.keys, command=findandpick_result_goto)


class ExportedResults(Results):
    """One Export Buffer's entries and where stepping is."""

    def __init__(self, buffer: Buffer, entries: Sequence[Entry[Any]]) -> None:
        self._buffer = buffer
        self.entries = tuple(entries)
        self.index = -1

    @property
    def buffer(self) -> Buffer:
        return self._buffer

    def go(self, ctx: CommandContext, move: ResultMove) -> Entry[Any]:
        if move is ResultMove.GOTO:
            if ctx.view.buffer is not self._buffer:
                raise ValueError("goto works in a findandpick results Buffer")
            index = ctx.view.selections.main.head.line
        elif move is ResultMove.PREVIOUS and self.index < 0:
            index = len(self.entries) - 1
        else:
            index = self.index + (1 if move is ResultMove.NEXT else -1)
        if not 0 <= index < len(self.entries):
            raise ValueError("no more results")
        self.index = index
        for view in ctx.layout.views():
            if view.buffer is self._buffer:
                go_to(view, index, 0)
        return self.entries[index]


class Exports:
    """Live Export Buffers: each is a run of ``RESULTS`` that owns its
    Buffer and provides its ``Results``, so closing either ends both."""

    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._runs: dict[BufferId, ActivityRun] = {}
        api.subscribe(BufferClosed, self._closed)

    def _closed(self, record: EventRecord[BufferClosed]) -> None:
        run = self._runs.pop(record.event.buffer, None)
        if run is not None:
            run.close()

    def shows_results(self, view: View) -> bool:
        return view.buffer.id in self._runs

    def create(self, ctx: CommandContext, picker: str, query: str, entries: Sequence[Entry[Any]],
               root: PurePosixPath) -> Buffer:
        """A read-only Buffer of ``entries``, shown below ``ctx.view``."""
        name = f"*findandpick: {picker} {query[:MAX_NAME_QUERY]}".rstrip() + "*"
        body = "\n".join(export_line(e, root) for e in entries)
        run = self.api.begin(RESULTS)
        with run.acting():
            buffer = self.api.buffers.create(name, text=body, read_only=True)
        results = ExportedResults(buffer, entries)
        run.provide(Results, results)
        run.in_scope(buffer).provide(Results, results)
        self._runs[buffer.id] = run
        self.api.attach(ExportKeys, buffer)
        target = ctx.view if not ctx.view.prompt else ctx.layout.recent_view()
        ctx.layout.open(buffer, beside=target, side=Direction.DOWN)
        return buffer

    async def jump(self, ctx: CommandContext, entry: Entry[Any]) -> View:
        """Open ``entry`` in a View that isn't showing results: the current one,
        else the most recently active tree View, else another focusable one in
        the tree, else a new one above."""
        if entry.location is None:
            raise ValueError(f"{entry.label!r} has no location")
        view = ctx.view
        if self.shows_results(view) or view.prompt:
            others = [v for v in (ctx.layout.recent_view(), *ctx.layout.views())
                      if not self.shows_results(v) and self.api.settings.get(FOCUSABLE, v)]
            buffer = await self.api.buffers.open(entry.location, create=False)
            if others:
                view = others[0]
                view.show(buffer)
            else:
                view = ctx.layout.open(buffer, beside=ctx.view, side=Direction.UP)
        else:
            view.show(await self.api.buffers.open(entry.location, create=False))
        go_to(view, entry.line, entry.col)
        return view
