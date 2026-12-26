"""Implements ``Annotations``: placed annotations per Origin, anchored
through edits, resolved again when their text goes (``service.py``).

Each entry keeps its anchor (Buffer, range, version) at the newest version
it was mapped to; ``BufferChanged`` maps it and marks it dirty when the
range collapsed, couldn't be mapped or no longer holds the quote, and a
task per Buffer resolves the dirty ones again. Drawing is ``render.py``'s.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    BufferClosed,
    BufferCreated,
    BufferMoved,
    EventRecord,
    SelectionChanged,
    SettingChanged,
)
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.implementations.resolve import Resolver, Where, at_version
from kelpye_core_plugins.annotations.interfaces import LABEL_TEXT, MAX_ANNOTATIONS, MAX_PER_SESSION, POPUP_ON_CURSOR
from kelpye_core_plugins.annotations.interfaces.models import (
    Annotation,
    QuoteSelector,
    RangeSelector,
    SelectorKind,
    TerminalCommandSelector,
)
from kelpye_core_plugins.annotations.interfaces.service import (
    Annotations,
    AnnotationsChanged,
    Origin,
    OriginState,
    Placed,
    Resolved,
    Stale,
    StaleReason,
    Unresolvable,
)

DEBOUNCE = 0.05
"""Seconds edits settle before dirty annotations are resolved again."""

_FAILS_ADD = frozenset(StaleReason) - {StaleReason.NOT_SHOWN}
"""What makes an item fail an all-or-nothing add; a terminal command whose
output copy mode hasn't shown yet is placed and shows once it has."""


@dataclass(frozen=True, slots=True)
class Spot:
    """Where a line range's text last was. Its line numbers alone may mean
    other text once the lines above changed."""

    range: Range
    digest: str  # of the text


@dataclass(eq=False)
class Entry:
    id: str
    seq: int
    annotation: Annotation
    key: str  # its Origin's
    location: Location | None  # the file or directory, to find it again when reopened
    buffer: BufferId | None = None
    range: Range | None = None
    version: int = 0
    stale: Stale | None = None
    walkthrough: str | None = None
    step: int | None = None
    dirty: bool = False
    spot: Spot | None = None  # a RangeSelector's

    def anchor(self, result: Resolved | Stale) -> None:
        """Take a resolution: anchored where it says, or stale, keeping the
        last range while its Buffer is the same."""
        if isinstance(result, Resolved):
            self.buffer, self.range, self.version, self.stale = result.buffer, result.range, result.version, None
            self.location = result.location or self.location
            return
        if result.buffer is not None and result.buffer != self.buffer:
            self.buffer, self.range = result.buffer, None
        self.stale = Stale(result.reason, result.detail)


@dataclass(eq=False)
class OriginRecord:
    origin: Origin
    visible: bool = True
    entries: dict[str, Entry] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Item:
    """One annotation resolved but not yet placed."""

    annotation: Annotation
    result: Resolved | Stale


class AnnotationsStore(Annotations):
    def __init__(self, api: PluginApi, resolver: Resolver) -> None:
        from kelpye_core_plugins.annotations.implementations.render import Renderer

        self.api = api
        self.resolver = resolver
        self.records: dict[str, OriginRecord] = {}
        self.entries: dict[str, Entry] = {}
        self.handed_over = False
        """A Reload took the annotations (``check_current``)."""
        self.live: set[str] = set()  # live Walkthroughs' run ids
        self.current: str | None = None  # the live Walkthrough's current step
        self.render = Renderer(api, self)
        self.seq = 0
        self._resolving: set[BufferId] = set()
        api.subscribe(BufferChanged, self._edited)
        api.subscribe(BufferClosed, self._closed)
        api.subscribe(BufferMoved, self._moved)
        api.subscribe(BufferCreated, self._opened)
        api.subscribe(SelectionChanged, lambda r: self.render.cursor_moved(r.event.view))
        api.subscribe(SettingChanged, self._setting)

    # --- reading ------------------------------------------------------------------------

    def current_range(self, e: Entry) -> Range | None:
        """``e``'s range against its Buffer's text now."""
        b = self.api.buffers.get(e.buffer) if e.buffer is not None else None
        if b is None or e.range is None:
            return None
        return at_version(b, e.range, e.version)

    def placed_of(self, e: Entry) -> Placed:
        r = self.current_range(e)
        b = self.api.buffers.get(e.buffer) if e.buffer is not None else None
        version = b.version if b is not None else 0
        resolution: Resolved | Stale
        if e.stale is not None:
            resolution = Stale(e.stale.reason, e.stale.detail, e.buffer, r)
        else:
            resolution = Resolved(e.location, e.buffer, r, version)
        return Placed(e.id, e.annotation, self.records[e.key].origin, resolution, e.walkthrough, e.step)

    def shown(self, e: Entry) -> bool:
        return self.records[e.key].visible or e.walkthrough in self.live

    def in_buffer(self, buffer: Buffer) -> list[Entry]:
        return [e for e in self.entries.values() if e.buffer == buffer.id]

    def under(self, buffer: Buffer, pos: Position) -> list[Entry]:
        """Shown entries whose range holds ``pos``: the current step first,
        then the newest."""
        found = [e for e in self.in_buffer(buffer)
                 if self.shown(e) and (r := self.current_range(e)) is not None and r.start <= pos <= r.end]
        return sorted(found, key=lambda e: (e.id != self.current, -e.seq))

    # --- Annotations --------------------------------------------------------------------

    async def add(self, origin: Origin, items: Sequence[Annotation], *, view: View | None = None,
                  partial: bool = False) -> tuple[Placed, ...]:
        self.check_room(origin, len(items))
        resolved = await self.resolve(origin, items, view, partial=partial)
        self.check_room(origin, len(items))  # others were placed meanwhile
        return self.place(origin, resolved)

    def check_room(self, origin: Origin, count: int, *, ending: Collection[str] = ()) -> None:
        """Raise ValueError unless ``count`` more fit once the Walkthroughs ``ending`` are gone."""
        stay = [e for e in self.entries.values() if e.walkthrough not in ending]
        if sum(e.key == origin.key for e in stay) + count > MAX_PER_SESSION:
            raise ValueError(f"at most {MAX_PER_SESSION} annotations per session; clear some first")
        if len(stay) + count > MAX_ANNOTATIONS:
            raise ValueError(f"kelpye holds at most {MAX_ANNOTATIONS} annotations, earlier sessions' included: "
                             "clear yours, or ask the user to clear some")

    def _works_in(self, origin: Origin) -> Workspace | None:
        """The Workspace the user started ``origin``'s session in; None for an agent from outside, which chose its own."""
        info = self.api.agent_sessions.get(origin.session) if origin.session is not None else None
        return self.api.workspaces.workspace_of(info.directory) if info is not None and info.launched else None

    async def resolve(self, origin: Origin, items: Sequence[Annotation], view: View | None, *, partial: bool,
                      replay: bool = False) -> list[Item]:
        """Resolve every item, opening only what the policy allows. Raises
        Unresolvable unless ``partial``, closing the Buffers it opened."""

        also = self._works_in(origin)

        async def where(a: Annotation) -> Where | Stale:
            if replay and isinstance(a.selector, TerminalCommandSelector):
                return Stale(StaleReason.REPLAYED, "a replayed file's terminal commands are gone")
            return await self.resolver.where(a.selector, view, also)

        wheres = await asyncio.gather(*(where(a) for a in items))
        opened: list[Buffer] = []

        async def resolve(a: Annotation, w: Where | Stale) -> Resolved | Stale:
            return w if isinstance(w, Stale) else await self.resolver.resolve(a.selector, w, opened)

        results = await asyncio.gather(*(resolve(a, w) for a, w in zip(items, wheres, strict=True)))
        self.check_current()
        failures = [(i, r) for i, r in enumerate(results) if isinstance(r, Stale) and r.reason in _FAILS_ADD]
        if failures and not partial:
            for b in opened:
                if not any(e.buffer == b.id for e in self.entries.values()):
                    self.api.buffers.close(b)
            raise Unresolvable(failures)
        return [Item(a, r) for a, r in zip(items, results, strict=True)]

    def place(self, origin: Origin, items: Sequence[Item], *, walkthrough: str | None = None) -> tuple[Placed, ...]:
        o = self.records.get(origin.key)
        if o is None:
            o = self.records[origin.key] = OriginRecord(origin)
        o.origin = origin
        added: list[Entry] = []
        for n, item in enumerate(items, 1):
            self.seq += 1
            e = Entry(f"a{self.seq}", self.seq, item.annotation, origin.key, None,
                      walkthrough=walkthrough, step=n if walkthrough is not None else None)
            e.anchor(item.result)
            self._remember(e)
            o.entries[e.id] = self.entries[e.id] = e
            added.append(e)
        self._redraw(added)
        self.api.emit(AnnotationsChanged(scope=GLOBAL_PATH, key=origin.key, added=tuple(e.id for e in added)))
        return tuple(self.placed_of(e) for e in added)

    def remove(self, key: str, ids: Collection[str] | None = None) -> tuple[str, ...]:
        o = self.records.get(key)
        if o is None:
            return ()
        gone = [e for e in o.entries.values() if e.walkthrough is None and (ids is None or e.id in ids)]
        return self._drop(gone)

    def remove_walkthrough(self, walkthrough: str) -> tuple[str, ...]:
        self.live.discard(walkthrough)
        steps = [e for e in self.entries.values() if e.walkthrough == walkthrough]
        if self.current is not None and any(e.id == self.current for e in steps):
            self.current = None
        return self._drop(steps)

    def _drop(self, gone: Sequence[Entry]) -> tuple[str, ...]:
        if not gone:
            return ()
        keys: dict[str, list[str]] = {}
        for e in gone:
            del self.entries[e.id]
            del self.records[e.key].entries[e.id]
            keys.setdefault(e.key, []).append(e.id)
        self.render.forget({e.id for e in gone})
        self._redraw(gone)
        for key, ids in keys.items():
            if not self.records[key].entries:
                del self.records[key]
                self.render.closed(key)
            self.api.emit(AnnotationsChanged(scope=GLOBAL_PATH, key=key, removed=tuple(ids)))
        return tuple(e.id for e in gone)

    def get(self, id: str) -> Placed | None:
        e = self.entries.get(id)
        return self.placed_of(e) if e is not None else None

    def placed(self, *, key: str | None = None, buffer: Buffer | None = None,
               within: Range | None = None) -> Sequence[Placed]:
        out: list[tuple[tuple[str, Position, int], Placed]] = []
        for e in self.entries.values():
            if (key is not None and e.key != key) or (buffer is not None and e.buffer != buffer.id):
                continue
            p = self.placed_of(e)
            r = p.resolution.range
            if within is not None and (r is None or r.end < within.start or r.start > within.end):
                continue
            out.append(((str(e.buffer), r.start if r is not None else Position(0, 0), e.seq), p))
        return [p for _, p in sorted(out, key=lambda x: x[0])]

    def origins(self) -> Sequence[OriginState]:
        live = {s.id for s in self.api.agent_sessions.live()}
        return [OriginState(o.origin, len(o.entries), o.visible, o.origin.session is not None and o.origin.session not in live)
                for o in self.records.values()]

    def set_visible(self, key: str, visible: bool) -> None:
        o = self.records[key]
        if o.visible == visible:
            return
        o.visible = visible
        entries = list(o.entries.values())
        if not visible:
            self.render.forget({e.id for e in entries if not self.shown(e)})
        self._redraw(entries)
        self.api.emit(AnnotationsChanged(scope=GLOBAL_PATH, key=key, visible=visible))

    # --- over a Reload ------------------------------------------------------------------

    def check_current(self) -> None:
        """Raise once a Reload has taken the annotations: a change made here now would be lost."""
        if self.handed_over:
            raise ValueError("kelpye reloaded its configuration meanwhile: try again")

    def restore(self, records: dict[str, OriginRecord], entries: Sequence[Entry], seq: int) -> None:
        """Take the last load's annotations and follow what their Buffers did since."""
        self.seq = seq
        self.entries = {e.id: e for e in entries}
        for e in entries:
            self.records.setdefault(e.key, records[e.key]).entries[e.id] = e
        for e in self.entries.values():
            if e.buffer is not None and self.api.buffers.get(e.buffer) is None:
                self._lost(e)
        for b in self.api.buffers.all():
            self._found(b)
            for e in self.in_buffer(b):
                e.location = b.location or e.location
            self._follow(b)
        self._redraw(self.entries.values())

    # --- drawing ------------------------------------------------------------------------

    def _redraw(self, entries: Iterable[Entry]) -> None:
        for id in {e.buffer for e in entries if e.buffer is not None}:
            if (b := self.api.buffers.get(id)) is not None:
                self.render.draw(b)

    def set_current(self, id: str | None) -> None:
        """Mark the live Walkthrough's current step."""
        before = self.entries.get(self.current) if self.current is not None else None
        self.current = id
        self._redraw(e for e in (before, self.entries.get(id) if id is not None else None) if e is not None)

    # --- anchoring ----------------------------------------------------------------------

    def _edited(self, record: EventRecord[BufferChanged]) -> None:
        if (b := self.api.buffers.get(record.event.buffer)) is not None:
            self._follow(b)

    def _follow(self, b: Buffer) -> None:
        """Map the annotations in ``b`` through its edits since."""
        dirty = False
        for e in self.in_buffer(b):
            if e.annotation.selector.kind is SelectorKind.TERMINAL_COMMAND:
                e.dirty = dirty = True  # a copy-mode snapshot replaced the text
                continue
            if e.range is None:  # stale: the edit may have brought it back
                e.dirty = dirty = True
                continue
            mapped = at_version(b, e.range, e.version)
            if mapped is None or (mapped.start == mapped.end and e.range.start != e.range.end):
                e.range, e.dirty, dirty = None, True, True
                continue
            e.range, e.version = mapped, b.version
            self._remember(e)
            selector = e.annotation.selector
            if isinstance(selector, QuoteSelector) and b.text.slice(mapped) != selector.exact:
                e.dirty = dirty = True
        if dirty:
            self._schedule(b)

    def _remember(self, e: Entry) -> None:
        if isinstance(e.annotation.selector, RangeSelector) and (r := self.current_range(e)) is not None:
            assert e.buffer is not None
            b = self.api.buffers.get(e.buffer)
            assert b is not None
            e.spot = Spot(r, _digest(b.text.slice(r)))

    async def _find(self, e: Entry, b: Buffer) -> Resolved | Stale:
        """``e`` again in ``b``, which changed or was reopened."""
        if e.spot is None:
            return await self.resolver.resolve(e.annotation.selector, Where(buffer=b))
        try:
            same = _digest(b.text.slice(e.spot.range)) == e.spot.digest
        except ValueError:  # past the end
            same = False
        return Resolved(b.location, b.id, e.spot.range, b.version) if same \
            else Stale(StaleReason.NOT_FOUND, "other text is on its lines now")

    def _schedule(self, b: Buffer) -> None:
        if b.id not in self._resolving:
            self._resolving.add(b.id)
            self.api.spawn_task(self._reresolve(b), name="annotations.reresolve")

    async def _reresolve(self, b: Buffer) -> None:
        try:
            while True:
                await asyncio.sleep(DEBOUNCE)
                dirty = [e for e in self.in_buffer(b) if e.dirty]
                if not dirty or self.api.buffers.get(b.id) is not b:
                    return
                for e in dirty:
                    e.dirty = False
                results = await asyncio.gather(*(self._find(e, b) for e in dirty))
                for e, result in zip(dirty, results, strict=True):
                    if e.id in self.entries and not e.dirty:
                        e.anchor(result if isinstance(result, Resolved)
                                 else Stale(StaleReason.CHANGED if result.reason is StaleReason.NOT_FOUND
                                            else result.reason, result.detail, b.id))
                self.render.draw(b)
        finally:
            self._resolving.discard(b.id)

    def _closed(self, record: EventRecord[BufferClosed]) -> None:
        for e in self.entries.values():
            if e.buffer == record.event.buffer:
                self._lost(e)

    def _lost(self, e: Entry) -> None:
        e.buffer, e.range, e.stale = None, None, Stale(StaleReason.CLOSED, "its Buffer was closed")

    def _moved(self, record: EventRecord[BufferMoved]) -> None:
        """Entries follow their file, so they are found again when it is reopened."""
        if (location := record.event.location) is None:
            return
        for e in self.entries.values():
            if e.buffer == record.event.buffer:
                e.location = location

    def _opened(self, record: EventRecord[BufferCreated]) -> None:
        if (b := self.api.buffers.get(record.event.buffer)) is not None:
            self._found(b)

    def _found(self, b: Buffer) -> None:
        """Look again in ``b`` for the annotations whose file it shows."""
        if b.location is None:
            return
        again = [e for e in self.entries.values()
                 if e.location == b.location and e.stale is not None and e.stale.reason is StaleReason.CLOSED]
        for e in again:
            e.buffer, e.dirty = b.id, True
        if again:
            self._schedule(b)

    def _setting(self, record: EventRecord[SettingChanged]) -> None:
        if record.event.setting.name in (LABEL_TEXT.name, POPUP_ON_CURSOR.name):
            self._redraw(self.entries.values())


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()
