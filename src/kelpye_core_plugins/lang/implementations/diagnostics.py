"""The diagnostics controller: implements ``ShownDiagnostics`` (see
``lang/interfaces/diagnostics.py`` for what it promises).

Per Buffer: one refresh task at a time, which waits ``DEBOUNCE`` and asks;
anything asking for a refresh meanwhile sets ``dirty`` so the task runs
once more. Buffers no View shows are only marked ``stale`` and refreshed
when one is shown.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace

from kelpye.interfaces.runtime.events import (
    BufferClosed,
    BufferCreated,
    EventRecord,
    ProvidersChanged,
    SettingChanged,
    ViewCreated,
    ViewSwitched,
)
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Miss, ProviderRef
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye.interfaces.text.selection import map_position
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.decoration import Decoration, GutterMark, Placement, Span, VirtualText
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import ViewId
from kelpye_core_plugins.lang.interfaces import DIAGNOSTIC_TEXT, DiagnosticText
from kelpye_core_plugins.lang.interfaces.diagnostics import DiagnosticsShown, Shown, ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.requests import (
    Diagnostic,
    Diagnostics,
    DiagnosticsChanged,
    DiagnosticTag,
    Severity,
)

DEBOUNCE = 0.05
LAYER = "diagnostics"
SEVERITY_NAME = {Severity.ERROR: "error", Severity.WARNING: "warning", Severity.INFORMATION: "info",
                 Severity.HINT: "hint"}
GUTTER = {Severity.ERROR: "E", Severity.WARNING: "W", Severity.INFORMATION: "I", Severity.HINT: "H"}
TAG_FACE = {DiagnosticTag.UNNECESSARY: "diagnostic-unnecessary", DiagnosticTag.DEPRECATED: "diagnostic-deprecated"}
MAX_TEXT = 200
"""Code points of a message drawn at the end of a line."""


def map_diagnostics(items: Iterable[Diagnostic], batches: Sequence[Sequence[TextEdit]]) -> tuple[Diagnostic, ...]:
    """``items`` moved through ``batches`` (as ``Buffer.edits_since`` gives)."""
    out = []
    for d in items:
        start, end = d.range.start, d.range.end
        for batch in batches:
            start, end = map_position(start, batch), map_position(end, batch)
        out.append(replace(d, range=Range(start, max(start, end))))
    return tuple(out)


def at_version(buffer: Buffer, version: int, items: tuple[Diagnostic, ...]) -> tuple[Diagnostic, ...] | None:
    """``items``, made against ``version``, against ``buffer``'s current
    text; None when the edits since can't be had."""
    if version == buffer.version:
        return items
    if version > buffer.version:
        return None
    batches = buffer.edits_since(version)
    return None if batches is None else map_diagnostics(items, batches)


def visible(text: Text, r: Range) -> Range:
    """``r`` clamped to ``text``, widened to one character when empty so
    it can be drawn."""
    start, end = text.clamp(r.start), text.clamp(r.end)
    if start != end:
        return Range(start, end)
    width = len(text.line(start.line))
    if start.col < width:
        return Range(start, Position(start.line, start.col + 1))
    if start.col > 0:
        return Range(Position(start.line, start.col - 1), start)
    return Range(start, end)


def first_line(message: str) -> str:
    line = message.strip().split("\n", 1)[0]
    return line if len(line) <= MAX_TEXT else line[: MAX_TEXT - 1] + "…"


def decorations(text: Text, shown: Sequence[Shown], mode: DiagnosticText) -> list[Decoration]:
    """Spans, one gutter mark per line and, unless ``mode`` is NONE, the
    worst message per line with ``(+n)`` for the rest."""
    out: list[Decoration] = []
    by_line: dict[int, list[Diagnostic]] = {}
    for s in shown:
        d = s.diagnostic
        r = visible(text, d.range)
        out.append(Span(r, f"diagnostic-{SEVERITY_NAME[d.severity]}"))
        out.extend(Span(r, TAG_FACE[t]) for t in sorted(d.tags))
        by_line.setdefault(r.start.line, []).append(d)
    for line, items in by_line.items():
        worst = min(items, key=lambda d: d.severity)
        face = f"diagnostic-{SEVERITY_NAME[worst.severity]}-text"
        out.append(GutterMark(line, StyledRun(GUTTER[worst.severity], (face,))))
        if mode is DiagnosticText.NONE:
            continue
        more = f" (+{len(items) - 1})" if len(items) > 1 else ""
        end = Position(line, len(text.line(line)))
        out.append(VirtualText(end, (StyledRun(f"  {first_line(worst.message)}{more}", (face,)),),
                               Placement.END_OF_LINE, cursor_line_only=mode is DiagnosticText.CURRENT_LINE))
    return out


def ordered(shown: Iterable[Shown]) -> tuple[Shown, ...]:
    return tuple(sorted(shown, key=lambda s: (s.diagnostic.range.start, s.diagnostic.severity)))


def step(shown: Sequence[Shown], at: Position, count: int, *, forward: bool,
         worst: Severity = Severity.HINT) -> Shown | None:
    """The ``count``-th diagnostic at least as severe as ``worst`` after
    (or before) ``at``, wrapping around; None when there are none."""
    items = [s for s in shown if s.diagnostic.severity <= worst]
    if not items:
        return None
    starts = [s.diagnostic.range.start for s in items]
    if forward:
        i = next((i for i, p in enumerate(starts) if p > at), len(items))
        return items[(i + max(count, 1) - 1) % len(items)]
    i = next((i for i in range(len(items) - 1, -1, -1) if starts[i] < at), -1)
    return items[(i - max(count, 1) + 1) % len(items)]


@dataclass(frozen=True, slots=True)
class _Report:
    version: int
    items: tuple[Diagnostic, ...]


@dataclass(eq=False)
class _State:
    reports: dict[ProviderRef, _Report] = field(default_factory=dict)
    shown: tuple[Shown, ...] = ()
    version: int = 0
    stale: bool = True
    dirty: bool = False
    running: bool = False


class DiagnosticsController(ShownDiagnostics):
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._states: dict[BufferId, _State] = {}
        api.subscribe(DiagnosticsChanged, self._on_changed)
        api.subscribe(ProvidersChanged, self._on_providers)
        api.subscribe(BufferCreated, lambda r: self._schedule_id(r.event.buffer))
        api.subscribe(BufferClosed, self._on_closed)
        api.subscribe(ViewSwitched, lambda r: self._on_view(r.event.view))
        api.subscribe(ViewCreated, lambda r: self._on_view(r.event.view))
        api.subscribe(SettingChanged, self._on_setting)
        for buffer in api.buffers.all():
            self.schedule(buffer)

    # --- ShownDiagnostics ---------------------------------------------------------------

    def current(self, buffer: Buffer) -> Sequence[Shown]:
        st = self._states.get(buffer.id)
        if st is None or not st.shown:
            return ()
        if st.version != buffer.version:
            mapped = at_version(buffer, st.version, tuple(s.diagnostic for s in st.shown))
            st.shown = () if mapped is None else ordered(
                Shown(d, s.provider) for d, s in zip(mapped, st.shown, strict=True))
            st.version = buffer.version
        return st.shown

    # --- scheduling ---------------------------------------------------------------------

    def schedule(self, buffer: Buffer) -> None:
        if not buffer.type.is_a(TEXT) or not buffer.listed:
            return
        st = self._states.setdefault(buffer.id, _State())
        if not self._shown(buffer):
            st.stale = True
            return
        st.stale = False
        if st.running:
            st.dirty = True
            return
        st.running = True
        self._api.spawn_task(self._run(buffer, st), name="lang.diagnostics")

    def _shown(self, buffer: Buffer) -> bool:
        return any(v.buffer is buffer for c in self._api.clients() for v in c.layout.views())

    async def _run(self, buffer: Buffer, st: _State) -> None:
        try:
            while True:
                await asyncio.sleep(DEBOUNCE)
                st.dirty = False
                if self._states.get(buffer.id) is not st:
                    return
                if not self._shown(buffer):
                    st.stale = True
                    return
                await self._refresh(buffer, st)
                if not st.dirty:
                    return
        finally:
            st.running = False

    async def _refresh(self, buffer: Buffer, st: _State) -> None:
        version = buffer.version
        with self._api.span("lang.diagnostics.refresh") as span:
            async with self._api.ask(Diagnostics(buffer=buffer)) as asking:
                answers = await asking.collect()
                misses, providers = dict(asking.misses), set(asking.providers)
            span.set("providers", len(providers))
            span.set("answers", len(answers))
            if buffer.version != version:
                span.set("stale", True)
                st.dirty = True  # edited during the ask: keep what is shown, ask again
                return
            for answer in answers:
                report = answer.value
                items = at_version(buffer, report.version, report.items)
                if items is not None:  # a report too old to map keeps the previous one
                    st.reports[answer.provider] = _Report(version, items)
            for provider, miss in misses.items():
                if miss is Miss.NONE:
                    st.reports.pop(provider, None)
            for provider in [p for p in st.reports if p not in providers]:
                del st.reports[provider]
            self._render(buffer, st)
            span.set("diagnostics", len(st.shown))

    def _render(self, buffer: Buffer, st: _State) -> None:
        shown: list[Shown] = []
        for provider, report in list(st.reports.items()):
            items = at_version(buffer, report.version, report.items)
            if items is None:
                del st.reports[provider]
                continue
            st.reports[provider] = _Report(buffer.version, items)
            shown.extend(Shown(d, provider) for d in items)
        st.shown, st.version = ordered(shown), buffer.version
        mode = self._api.settings.get(DIAGNOSTIC_TEXT, buffer)
        layer = self._api.decoration_layer(buffer, LAYER)
        layer.replace(decorations(buffer.text, st.shown, mode), version=buffer.version)
        self._api.emit(DiagnosticsShown(scope=buffer.scope_path, buffer=buffer.id))

    # --- events -------------------------------------------------------------------------

    def _schedule_id(self, id: BufferId) -> None:
        buffer = self._api.buffers.get(id)
        if buffer is not None:
            self.schedule(buffer)

    def _on_closed(self, record: EventRecord[BufferClosed]) -> None:
        self._states.pop(record.event.buffer, None)

    def _on_changed(self, record: EventRecord[DiagnosticsChanged]) -> None:
        locations = record.event.locations
        for buffer in self._api.buffers.all():
            if locations is None or buffer.location in locations:
                self.schedule(buffer)

    def _on_providers(self, record: EventRecord[ProvidersChanged]) -> None:
        provider = record.event.provider
        if Diagnostics not in provider.requests:
            return
        if not record.event.added:
            for id, st in list(self._states.items()):
                buffer = self._api.buffers.get(id)
                if buffer is not None and st.reports.pop(provider, None) is not None:
                    self._render(buffer, st)
        for buffer in self._api.buffers.all():
            self.schedule(buffer)

    def _on_view(self, id: ViewId) -> None:
        view = self._api.view(id)
        if view is None:
            return
        st = self._states.get(view.buffer.id)
        if st is None or st.stale:
            self.schedule(view.buffer)

    def _on_setting(self, record: EventRecord[SettingChanged]) -> None:
        if record.event.setting.name != DIAGNOSTIC_TEXT.name:
            return
        for id, st in self._states.items():
            buffer = self._api.buffers.get(id)
            if buffer is not None and st.reports:
                self._render(buffer, st)
