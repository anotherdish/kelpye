"""The picker's two panes: results and preview, as Floating Views centred
on the screen (``findandpick.layout``). The prompt line stays in the Echo
Area.

Everything here belongs to one session's child owner, so closing the
session closes the floats and Buffers with it.
"""

from __future__ import annotations

import collections
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath
from typing import Any

from kelpye.interfaces.core_settings import FOCUSABLE, WRAP
from kelpye.interfaces.hosts.host import FileKind, FileTooLarge, HostError
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.cells import cell_width
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.prompt import ActivePrompt
from kelpye.interfaces.ui.view import AtCenter, AtCorner, Corner, Layout, View, Wrap
from kelpye_core_plugins.findandpick.implementations.search import clean, shown
from kelpye_core_plugins.findandpick.interfaces import Preview

NARROW = 100
"""Below this many columns a horizontal layout puts the preview below."""
BINARY_SNIFF = 8192
CACHE = 32
MAX_LISTED = 500
"""Names a directory's preview shows."""
MARK = "+ "
UNMARKED = "  "
_ONE_LINE = str.maketrans({"\n": " ", "\r": " "})


def set_text(buffer: Buffer, body: str) -> None:
    """Replace all of ``buffer``'s text (the caller must own it)."""
    if str(buffer.text) == body:
        return
    t = buffer.text
    last = t.line_count - 1
    buffer.apply([TextEdit(Range(Position(0, 0), Position(last, len(t.line(last)))), body)])


def runs(positions: Sequence[int]) -> list[tuple[int, int]]:
    """Ascending ``positions`` as ``(start, end)`` runs of adjacent ones."""
    out: list[tuple[int, int]] = []
    for p in sorted(positions):
        if out and out[-1][1] == p:
            out[-1] = (out[-1][0], p + 1)
        elif not out or p >= out[-1][1]:
            out.append((p, p + 1))
    return out


def render(active: ActivePrompt, height: int, width: int, root: str = "") -> tuple[str, list[Span]]:
    """The results pane, ``height`` lines cut to ``width``: ``root`` if there
    is one, a status line, then the window of candidates around the
    selection, each marked or not."""
    width = max(width, 10)
    status = f"{len(active.candidates)}/{active.total}"
    if active.marks:
        status += f"  {active.marks} marked"
    if active.loading:
        status += "  …"
    head = [(root, "findandpick-root")] if root else []
    head.append((status[:width], "findandpick-status"))
    lines = [text for text, _ in head]
    spans = [Span(Range(Position(row, 0), Position(row, len(text))), face) for row, (text, face) in enumerate(head)]
    rows = max(height - len(head), 1)
    selected = active.selected
    start = selected - rows + 1 if selected is not None and selected >= rows else 0
    for row, i in enumerate(range(start, min(start + rows, len(active.candidates))), start=len(head)):
        c = active.candidates[i]
        label = c.label.translate(_ONE_LINE)
        text = label + (f"  {c.detail.translate(_ONE_LINE)}" if c.detail else "")
        marked = i in active.marked
        line = ((MARK if marked else UNMARKED) + text)[:width]
        lines.append(line)
        if i == selected:
            spans.append(Span(Range(Position(row, 0), Position(row, len(line))), "findandpick-selected"))
        if marked:
            spans.append(Span(Range(Position(row, 0), Position(row, 1)), "findandpick-marked"))
        detail_at = len(label) + 2
        matched = [p for p in c.positions if p < len(label)] + [detail_at + p for p in c.detail_positions]
        for a, z in runs(matched):
            a, z = a + len(MARK), min(z + len(MARK), len(line))
            if a < z:
                spans.append(Span(Range(Position(row, a), Position(row, z)), "findandpick-match"))
    return "\n".join(lines), spans


def shown_root(root: Location, home: PurePosixPath, width: int) -> str:
    """``root`` as a directory, cut from the left to ``width`` so its own
    name stays in sight."""
    text = clean(shown(root, home)).rstrip("/") + "/"
    return text if cell_width(text) <= width else "…" + text[-max(width - 1, 1):]


class PickerUI:
    """The results and preview floats of one session, on one Client."""

    def __init__(self, api: PluginApi, owner: ChildRegistrar, layout: Layout, *, mode: str,
                 width: float, height: float, max_bytes: int, opens_buffers: bool) -> None:
        self.api = api
        self.owner = owner
        self.layout = layout
        self.mode = mode
        self.placed = mode
        self.max_bytes = max_bytes
        self.opens_buffers = opens_buffers
        self.preview_opened: set[BufferId] = set()  # Buffers opened only to preview them
        self._cache: collections.OrderedDict[tuple[Location, int, int], str] = collections.OrderedDict()
        with owner.acting():
            self.results_buffer = api.buffers.create("*findandpick*", listed=False, read_only=True)
            self.preview_buffer = api.buffers.create("*findandpick preview*", listed=False, read_only=True)
            if mode == "bottom":
                self.results = layout.float(self.results_buffer, AtCorner(Corner.BOTTOM_LEFT), width=1.0,
                                            height=min(height, 0.5), face="findandpick")
            else:
                self.results = layout.float(self.results_buffer, AtCenter(), width=width, height=height,
                                            face="findandpick")
            anchor, w, h = self._preview_place(mode)
            self.preview = layout.float(self.preview_buffer, anchor, width=w, height=h, face="findandpick")
            for view in (self.results, self.preview):  # the View's Scope: the preview draws other Buffers too
                owner.in_scope(view).values.set(FOCUSABLE, False)
                owner.in_scope(view).values.set(WRAP, Wrap.OFF)  # a row per result; the preview clips

    def _preview_place(self, mode: str) -> tuple[AtCorner, float, float]:
        if mode == "vertical":
            return AtCorner(Corner.BOTTOM_LEFT, self.results.id), 1.0, 0.5
        return AtCorner(Corner.TOP_RIGHT, self.results.id), 0.5, 1.0

    def alive(self, view: View) -> bool:
        return any(f is view for f in self.layout.floats())

    # --- results --------------------------------------------------------------------

    def show(self, active: ActivePrompt, root: Location | None, home: PurePosixPath) -> None:
        """Draw ``active``'s candidates, first moving the preview below the
        results if the screen is too narrow for side by side, and ``root``
        above them."""
        if not self.alive(self.results):
            return
        placed = "vertical" if self.mode == "horizontal" and 0 < active.view.width < NARROW else self.mode
        with self.owner.acting():
            if placed != self.placed and self.alive(self.preview):
                anchor, w, h = self._preview_place(placed)
                self.layout.float(self.preview_buffer, anchor, width=w, height=h, face="findandpick")
                self.placed = placed
            height = self.results.height or 20
            width = self.results.width or 80
            rows = height // 2 if self.placed == "vertical" else height
            if self.placed != "vertical":
                width = width // 2 - 1
            body, spans = render(active, rows, width,
                                 shown_root(root, home, max(width, 10)) if root is not None else "")
            b = self.results_buffer
            set_text(b, body)
            self.owner.decoration_layer(b, "findandpick-results").replace(spans, version=b.version)

    # --- preview --------------------------------------------------------------------

    def scroll(self, halves: int) -> None:
        """Scroll the preview by ``halves`` half pages (negative: up)."""
        if self.alive(self.preview):
            step = max((self.preview.height or 10) // 2, 1)
            self.preview.scroll_rows(halves * step)

    def clear(self) -> None:
        self._text("", None, ())

    async def load(self, preview: Preview | None, current: Callable[[], bool] = lambda: True, *,
                   context: Buffer | Workspace | None = None) -> None:
        """Show ``preview``: read its file (capped, cached), peek at its
        Buffer, or show its text. Nothing is shown once ``current()`` is False,
        so a slow read can't replace a newer preview. A file Buffer opened
        for it is opened with ``context`` (``Picker.open_context``)."""
        if preview is None:
            self.clear()
        elif preview.text is not None:
            self._text(preview.text, preview.line, preview.matches)
        elif preview.buffer is not None:
            self._peek(preview.buffer, preview.line, preview.matches)
        elif preview.location is not None:
            if self.opens_buffers:
                await self._open(preview, current, context)
            else:
                text = await self._read(preview.location)
                if current():
                    self._text(text, preview.line, preview.matches)

    async def _read(self, location: Location) -> str:
        try:
            host = await self.api.host(location.host)
            stat = await host.stat(location.path)
            if stat.kind == FileKind.DIRECTORY:
                found = sorted(await host.list_dir(location.path), key=lambda e: e.name)
                return "\n".join(clean(e.name) + ("/" if e.stat.kind == FileKind.DIRECTORY else "")
                                 for e in found[:MAX_LISTED]) or "[empty]"
            if stat.kind != FileKind.FILE:
                return f"[not a file: {stat.kind}]"
            key = (location, stat.mtime_ns, stat.size)
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            data, _ = await host.read(location.path, max_bytes=self.max_bytes)
        except FileTooLarge as e:
            return f"[too large: {e.size} bytes]"
        except (HostError, OSError) as e:
            return f"[can't read: {e}]"
        text = "[binary]" if b"\0" in data[:BINARY_SNIFF] else data.decode("utf-8", errors="replace")
        self._cache[key] = text
        while len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        return text

    async def _open(self, preview: Preview, current: Callable[[], bool], context: Buffer | Workspace | None) -> None:
        assert preview.location is not None
        before = self.api.buffers.find(preview.location)
        try:
            buffer = before or await self.api.buffers.open(preview.location, context=context)
        except IsADirectoryError:
            text = await self._read(preview.location)
            if current():
                self._text(text, None, ())
            return
        except (HostError, OSError, ValueError) as e:
            self._text(f"[can't open: {e}]", None, ())
            return
        if before is None:
            self.preview_opened.add(buffer.id)
        if current():
            self._peek(buffer, preview.line, preview.matches)

    def _peek(self, buffer: Buffer, line: int | None, matches: Sequence[Range]) -> None:
        if not self.alive(self.preview):
            return
        try:
            with self.owner.acting():
                self.preview.peek(buffer, at=Position(line, 0) if line is not None else None)
        except ValueError as e:  # it closed meanwhile, or may hold a secret
            self._text(f"[can't preview: {e}]", None, ())
            return
        self._decorate(buffer, line, matches)

    def _text(self, text: str, line: int | None, matches: Sequence[Range]) -> None:
        if not self.alive(self.preview):
            return
        if self.preview.peeking is not None:
            self.preview.peeking.close()
        with self.owner.acting():
            set_text(self.preview_buffer, text)
        self._decorate(self.preview_buffer, line, matches)
        self.preview.scroll_to(max((line or 0) - (self.preview.height or 10) // 2, 0), 0)

    def _decorate(self, buffer: Buffer, line: int | None, matches: Sequence[Range]) -> None:
        text = buffer.text
        spans: list[Any] = []
        if line is not None and 0 <= line < text.line_count:
            spans.append(Span(Range(Position(line, 0), Position(line, len(text.line(line)))),
                              "findandpick-preview-line"))
            for r in matches:
                if r.start.line == r.end.line < text.line_count:
                    end = min(r.end.col, len(text.line(r.end.line)))
                    if r.start.col < end:
                        spans.append(Span(Range(r.start, Position(r.end.line, end)), "findandpick-match"))
        with self.owner.acting():
            layer = self.owner.decoration_layer(buffer, "findandpick-preview", view=self.preview, priority=1)
            layer.replace(spans, version=buffer.version)
