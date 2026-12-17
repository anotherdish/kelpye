"""Exported results: a read-only Buffer of ``path:line:col: text`` lines
(``C-q`` in a picker), and moving through them with ``findandpick-results``
(``RET``/``gf`` in that Buffer, ``]q``/``[q`` anywhere).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, ClassVar

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.ui.keymap import ANY_STATE
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.findandpick.interfaces import Entry, KeyTable, bind_keys, go_to, keys_field
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.view import Direction, View

RESULTS_COMMAND = "findandpick-results"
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
    ``findandpick-results action=<action>`` (``goto``, ``next``, ``previous``)."""

    name: ClassVar[str] = "findandpick-export"
    Config: ClassVar[type] = ExportConfig

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        bind_keys(at, self.config.keys, command=RESULTS_COMMAND)


@dataclass(eq=False)
class Export:
    buffer: Buffer
    entries: Sequence[Entry[Any]]
    index: int = -1


class Exports:
    """Exported results Buffers, newest last."""

    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._exports: dict[BufferId, Export] = {}

    def _live(self) -> list[Export]:
        for key, e in list(self._exports.items()):
            if self.api.buffers.get(key) is not e.buffer:
                del self._exports[key]
        return list(self._exports.values())

    def create(self, ctx: CommandContext, picker: str, query: str, entries: Sequence[Entry[Any]],
               root: PurePosixPath) -> Buffer:
        """A read-only Buffer of ``entries``, shown below ``ctx.view``."""
        name = f"*findandpick: {picker} {query[:MAX_NAME_QUERY]}".rstrip() + "*"
        body = "\n".join(export_line(e, root) for e in entries)
        buffer = self.api.buffers.create(name, text=body, read_only=True)
        self._live()
        self._exports[buffer.id] = Export(buffer, tuple(entries))
        self.api.attach(ExportKeys, buffer)
        target = ctx.view if not ctx.view.prompt else ctx.layout.recent_tree_view()
        ctx.layout.open(buffer, beside=target, side=Direction.DOWN)
        return buffer

    def go(self, ctx: CommandContext, action: str) -> Entry[Any]:
        """Jump to the entry at the cursor (``goto``) or the next or previous
        one of the export in ``ctx.view``, else of the newest export."""
        live = self._live()
        export = self._exports.get(ctx.view.buffer.id) or (live[-1] if live else None)
        if export is None:
            raise ValueError("no exported findandpick results")
        if action == "goto":
            if ctx.view.buffer is not export.buffer:
                raise ValueError("goto works in a findandpick results Buffer")
            index = ctx.view.selections.main.head.line
        elif action in ("next", "previous"):
            index = export.index + (1 if action == "next" else -1)
            if export.index < 0 and action == "previous":
                index = len(export.entries) - 1
        else:
            raise ValueError(f"unknown action {action!r}: goto, next or previous")
        if not 0 <= index < len(export.entries):
            raise ValueError("no more results")
        export.index = index
        for view in ctx.layout.views():
            if view.buffer is export.buffer:
                go_to(view, index, 0)
        return export.entries[index]

    async def jump(self, ctx: CommandContext, entry: Entry[Any]) -> View:
        """Open ``entry`` in a View that isn't showing results: the current one,
        else the most recently active tree View, else another focusable one in
        the tree, else a new one above."""
        if entry.location is None:
            raise ValueError(f"{entry.label!r} has no location")
        view = ctx.view
        if view.buffer.id in self._exports or view.prompt:
            others = [v for v in (ctx.layout.recent_tree_view(), *ctx.layout.views())
                      if v.buffer.id not in self._exports and self.api.settings.get(FOCUSABLE, v)]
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
