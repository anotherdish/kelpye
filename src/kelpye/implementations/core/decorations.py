"""Decoration Layers and view decorators (ui/decoration.py).

A layer stores its Decorations and maps them through every edit of its
Buffer, the way Selections move (``map_position``), with one rule per type
for when an edit drops a Decoration:

- Span: when its non-empty range collapses to nothing.
- VirtualText: when a deletion spans ``at`` (``at`` strictly inside the
  edited range).
- GutterMark and EmbedBlock: when their line is deleted. They are anchored
  at the start of the line and move with its text, so text inserted at the
  start of the line (or new lines above it) pushes them along. The line
  counts as deleted when an edit's range runs across the line's start, or
  starts there and runs past the line's end. Joining the line onto the one
  above (deleting just the line break) keeps them, on the joined line.

``replace`` maps the given Decorations (and ``within``) through the edits
made since ``version`` with the same rules, using ``Buffer.edits_since``.

View decorators are called while a Frame is built, as their owner and in a
``view.decorate`` span. A failing decorator is logged against its owner and
removed after ``events.max_failures`` failures in a row.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner, run_as
from kelpye.implementations.core.scopes import holds
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import AnyOf, Scope, alternatives
from kelpye.interfaces.text.selection import map_position
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import (
    Decoration,
    EmbedBlock,
    GutterMark,
    OriginLabel,
    Span,
    ViewDecorator,
    VirtualText,
)
from kelpye.interfaces.ui.embed import Browser, Terminal

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.embeds import EmbedImpl
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.decorations")

_DECORATIONS = (Span, VirtualText, GutterMark, EmbedBlock, OriginLabel)
_order = count()

type Batch = Sequence[TextEdit]


# --- mapping through edits ----------------------------------------------------------


def _after(pos: Position, text: str) -> Position:
    *above, last = text.split("\n")
    return Position(pos.line + len(above), len(last)) if above else Position(pos.line, pos.col + len(last))


def _line_of(line: int, batch: Batch) -> int | None:
    """Where a line-anchored Decoration on ``line`` goes, or None if the
    line was deleted (see the module docstring).
    """
    start = Position(line, 0)
    inserted = ""
    for e in batch:
        s, t = e.range.start, e.range.end
        if s < start < t or (s == start and t.line > line):
            return None
        if s == start == t:
            inserted += e.text
    return _after(map_position(start, batch), inserted).line


def map_decoration(d: Decoration, batch: Batch) -> Decoration | None:
    """``d`` after ``batch``, or None if the batch drops it."""
    if isinstance(d, Span):
        r = Range(map_position(d.range.start, batch), map_position(d.range.end, batch))
        if r.empty and not d.range.empty:
            return None
        return d if r == d.range else Span(r, d.face)
    if isinstance(d, VirtualText):
        if any(e.range.start < d.at < e.range.end for e in batch):
            return None
        at = map_position(d.at, batch)
        return d if at == d.at else dataclasses.replace(d, at=at)
    if isinstance(d, OriginLabel):
        if any(e.range.start < d.at < e.range.end for e in batch):
            return None
        at = map_position(d.at, batch)
        return d if at == d.at else OriginLabel(at, d.notification)
    line = _line_of(d.line, batch)
    if line is None:
        return None
    if line == d.line:
        return d
    if isinstance(d, GutterMark):
        return GutterMark(line, d.run)
    return EmbedBlock(line, d.embed, d.rows, d.cols)


def _map_all(decorations: Iterable[Decoration], batch: Batch) -> list[Decoration]:
    out = []
    for d in decorations:
        m = map_decoration(d, batch)
        if m is not None:
            out.append(m)
    return out


def start_of(d: Decoration) -> Position:
    if isinstance(d, Span):
        return d.range.start
    if isinstance(d, (VirtualText, OriginLabel)):
        return d.at
    return Position(d.line, 0)


def lines_of(d: Decoration) -> tuple[int, int]:
    """First and last line ``d`` touches."""
    if isinstance(d, Span):
        return d.range.start.line, d.range.end.line
    if isinstance(d, (VirtualText, OriginLabel)):
        return d.at.line, d.at.line
    return d.line, d.line


def _intersects(d: Decoration, r: Range) -> bool:
    if isinstance(d, Span):
        return d.range.start <= r.end and r.start <= d.range.end
    if isinstance(d, (VirtualText, OriginLabel)):
        return r.start <= d.at <= r.end
    return r.start.line <= d.line <= r.end.line


# --- layers -------------------------------------------------------------------------


class DecorationLayerImpl:
    """Implements ``DecorationLayer``."""

    def __init__(self, core: Core, owner: Owner, buffer: BufferImpl, name: str, view: ViewImpl | None,
                 priority: int) -> None:
        self.core = core
        self.owner = owner
        self.buffer = buffer
        self._name = name
        self.view = view
        self._priority = priority
        self.order = next(_order)
        self.decorations: list[Decoration] = []
        self.unlisten: Callable[[], None] = buffer.add_listener(self._edited)

    @property
    def name(self) -> str:
        return self._name

    @property
    def priority(self) -> int:
        return self._priority

    def _edited(self, batch: Batch) -> None:
        if self.decorations:
            self.decorations = _map_all(self.decorations, batch)

    def _check(self, d: Any) -> None:
        if not isinstance(d, _DECORATIONS):
            raise TypeError(f"not a Decoration: {type(d).__name__}")
        if isinstance(d, EmbedBlock):
            if d.rows < 1 or (d.cols is not None and d.cols < 1):
                raise ValueError("an EmbedBlock needs rows and cols of at least 1")
            embed = self.core.embeds.get(d.embed)
            if embed is None or embed.closed:
                raise ValueError(f"Embed {d.embed} is closed")
            if isinstance(embed.content, Terminal):
                raise ValueError("a Terminal can only be placed over a whole View")
            if embed.owner_ is not self.owner:
                raise ValueError(f"Embed {d.embed} belongs to another owner")

    def replace(self, decorations: Iterable[Decoration], *, version: int, within: Range | None = None) -> bool:
        new = list(decorations)
        for d in new:
            self._check(d)
        batches = self.buffer.edits_since(version)
        if batches is None:
            return False
        for batch in batches:
            new = _map_all(new, batch)
            if within is not None:
                within = Range(map_position(within.start, batch), map_position(within.end, batch))
        if within is None:
            self.decorations = new
        else:
            self.decorations = [d for d in self.decorations if not _intersects(d, within)] + new
        self.core.invalidate()
        return True

    def query(self, within: Range) -> Sequence[Decoration]:
        return sorted((d for d in self.decorations if _intersects(d, within)), key=start_of)

    def drop_embed(self, embed: str) -> bool:
        kept = [d for d in self.decorations if not (isinstance(d, EmbedBlock) and d.embed == embed)]
        changed = len(kept) != len(self.decorations)
        self.decorations = kept
        return changed


# --- what a View draws ---------------------------------------------------------------


@dataclass(eq=False, slots=True)
class _Decorator:
    owner: Owner
    scopes: tuple[Scope, ...]  # any of them
    fn: ViewDecorator
    priority: int
    order: int = field(default_factory=lambda: next(_order))
    failures: int = 0


@dataclass(eq=False, slots=True)
class Source:
    """One layer's or decorator's Decorations for the visible lines. Each
    Source with GutterMarks gets its own gutter column.
    """

    priority: int
    order: int
    decorations: list[Decoration]


@dataclass(frozen=True, slots=True)
class Block:
    """An EmbedBlock as drawn in one View. ``header`` is the row the core
    draws above the Embed: the owner's label, or a Browser's address.
    """

    line: int
    embed: EmbedImpl
    rows: int
    cols: int | None
    label: str | None

    @property
    def header(self) -> bool:
        return self.label is not None or isinstance(self.embed.content, Browser)

    @property
    def total(self) -> int:
        return self.rows + (1 if self.header else 0)


class DecorationRegistry:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._layers: dict[tuple[int, str, str], DecorationLayerImpl] = {}
        self._decorators: list[_Decorator] = []

    def layer(self, owner: Owner, buffer: BufferImpl, name: str, *, view: Any, priority: int) -> DecorationLayerImpl:
        b = self.core.buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} isn't open")
        key = (id(owner), buffer.id, name)
        existing = self._layers.get(key)
        if existing is not None and existing.owner is owner:
            return existing
        layer = DecorationLayerImpl(self.core, owner, b, name, view, priority)
        self._layers[key] = layer

        def release() -> None:
            layer.unlisten()
            if self._layers.get(key) is layer:
                del self._layers[key]
                self.core.invalidate()

        untrack = self.core.scopes.own(owner, b.scope, release)
        if view is not None:
            self.core.scopes.own(None, view.scope, lambda: (untrack(), release()))
        return layer

    def layers_for(self, view: ViewImpl) -> list[DecorationLayerImpl]:
        """Layers drawn in ``view``, lowest priority first."""
        return sorted(
            (l for l in self._layers.values() if l.buffer is view.buffer and (l.view is None or l.view is view)),
            key=lambda l: (l.priority, l.order),
        )

    def drop_embed(self, embed: str) -> None:
        """Remove every EmbedBlock of a closed Embed."""
        if any([layer.drop_embed(embed) for layer in self._layers.values()]):
            self.core.invalidate()

    def blocks(self, view: ViewImpl) -> dict[int, list[Block]]:
        """EmbedBlocks drawn in ``view`` by line, highest priority first."""
        out: dict[int, list[Block]] = {}
        for layer in reversed(self.layers_for(view)):
            for d in layer.decorations:
                if not isinstance(d, EmbedBlock):
                    continue
                embed = self.core.embeds.get(d.embed)
                if embed is None or embed.closed:
                    continue
                out.setdefault(d.line, []).append(Block(d.line, embed, d.rows, d.cols, embed.owner_.label))
        return out

    def add_view_decorator(self, owner: Owner, scope: Scope | AnyOf, fn: ViewDecorator, priority: int) -> None:
        d = _Decorator(owner, alternatives(scope), fn, priority)
        self._decorators.append(d)

        def release() -> None:
            if d in self._decorators:
                self._decorators.remove(d)
                self.core.invalidate()

        self.core.scopes.own(owner, scope, release)
        self.core.invalidate()

    def collect(self, view: ViewImpl, first: int, last: int) -> list[Source]:
        """Spans, VirtualText and GutterMarks on lines ``first..last`` from
        the layers drawn in ``view`` and from the view decorators that
        apply to it, lowest priority first.
        """
        sources: list[Source] = []
        for layer in self.layers_for(view):
            found: list[Decoration] = []
            for d in layer.decorations:
                if isinstance(d, EmbedBlock):
                    continue
                a, b = lines_of(d)
                if a <= last and b >= first:
                    found.append(d)
            if found:
                sources.append(Source(layer.priority, layer.order, found))
        if last >= first:
            sources.extend(self._decorate(view, first, last))
        sources.sort(key=lambda s: (s.priority, s.order))
        return sources

    def _decorate(self, view: ViewImpl, first: int, last: int) -> list[Source]:
        out: list[Source] = []
        path = view.scope_path
        for d in list(self._decorators):
            if not any(holds(s, path) for s in d.scopes):
                continue
            try:
                with run_as(d.owner), self.core.tracer.span("view.decorate", owner=d.owner.name):
                    found: list[Decoration] = [x for x in d.fn(view, first, last) if isinstance(x, _DECORATIONS)
                             and not isinstance(x, EmbedBlock)]
            except Exception:  # noqa: BLE001 - handled like an Event callback failure
                log.warning("a view decorator of %s failed", d.owner.name, exc_info=True)
                d.failures += 1
                limit = self.core.settings.get(core_settings.EVENTS_MAX_FAILURES)
                if d.failures >= limit and d in self._decorators:
                    self._decorators.remove(d)
                    log.warning("a view decorator of %s was removed after %d failures", d.owner.name, d.failures)
                continue
            d.failures = 0
            if found:
                out.append(Source(d.priority, d.order, found))
        return out
