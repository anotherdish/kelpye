"""Drawing annotations: per Origin, a labelled child owner holds a
Decoration Layer on each Buffer (a span, a gutter mark, the label at the end
of the line) and that Origin's popup Buffers, so everything shown carries
the Origin's Owner Label.

One popup per Client: a Floating View of the Origin's ``*annotation*.md``
Buffer for that Client, above the annotation (or in a corner, for one with
no text range), opened when the cursor enters an annotation
(``annotations.popup_on_cursor``) and closed when it leaves.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.cells import wrap
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.decoration import Decoration, GutterMark, Placement, Span, VirtualText
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import AtCorner, AtPosition, Corner, Region, Side, View, ViewId
from kelpye_core_plugins.annotations.interfaces import (
    LABEL_TEXT,
    OUTLINE,
    POPUP,
    POPUP_BUFFER,
    POPUP_ON_CURSOR,
    LabelText,
)
from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUps

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi
    from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore, Entry, OriginRecord

LAYER = "annotations"
GUTTER = "◆"
MAX_WIDTH = 80
"""The popup's width at most; its text is wrapped to fit (``wrap_markdown``)."""
MAX_HEIGHT = 20
_HANG = re.compile(r" *(?:[-*+]|\d+[.)]|>)? *")
"""A line's indent and list or quote marker: wrapped rows line up after it."""
FOLLOW_UP = "? "
"""How a follow-up line in a popup starts; RET there asks it."""


def visible(text: Text, r: Range) -> Range:
    """``r`` clamped to ``text``, one character wide when empty so it shows."""
    start, end = text.clamp(r.start), text.clamp(r.end)
    if start != end:
        return Range(start, end)
    width = len(text.line(start.line))
    if start.col < width:
        return Range(start, Position(start.line, start.col + 1))
    return Range(Position(start.line, start.col - 1), start) if start.col > 0 else Range(start, end)


def wrap_markdown(text: str, width: int) -> str:
    """``text`` with each line longer than ``width`` Cells wrapped, rows after
    the first lined up after its indent and list or quote marker. Lines in
    fenced code blocks are kept whole, since breaking code changes it."""
    out: list[str] = []
    fenced = False
    for line in text.split("\n"):
        fence = line.lstrip().startswith(("```", "~~~"))
        fenced ^= fence
        if fence or fenced:
            out.append(line)
            continue
        hang = m.group() if (m := _HANG.match(line)) is not None and m.end() < len(line) else ""
        out += wrap(line, width, " " * len(hang) if len(hang) < width // 2 else "")
    return "\n".join(out)


def follow_ups_for(api: PluginApi) -> FollowUps | None:
    """The assistant that takes follow-ups, if any."""
    try:
        return api.service(FollowUps)
    except ServiceUnavailable:
        return None


@dataclass(eq=False)
class Popup:
    client: ClientContext
    entry: str
    view: ViewId  # the View it is about
    float: View
    asks: Mapping[int, str]  # line -> the follow-up RET there asks


class Renderer:
    def __init__(self, api: PluginApi, store: AnnotationsStore) -> None:
        self.api = api
        self.store = store
        self.popups: dict[ClientId, Popup] = {}
        self._buffers: dict[tuple[str, ClientId], Buffer] = {}
        self._children: dict[str, ChildRegistrar] = {}
        self._numbers = itertools.count(1)

    def child(self, o: OriginRecord) -> ChildRegistrar:
        """What is drawn for ``o`` is owned by, under its Origin's label."""
        key = o.origin.key
        if key not in self._children:
            self._children[key] = self.api.child(f"origin-{next(self._numbers)}", label=o.origin.label)
        return self._children[key]

    # --- layers -------------------------------------------------------------------------

    def draw(self, buffer: Buffer) -> None:
        """Replace every Origin's layer on ``buffer``."""
        with self.api.span("annotations.render") as span:
            mode = self.api.settings.get(LABEL_TEXT, buffer)
            text = buffer.text
            drawn = 0
            for o in list(self.store.records.values()):
                entries = [e for e in o.entries.values() if e.buffer == buffer.id and self.store.shown(e)]
                if not entries and o.origin.key not in self._children:
                    continue
                decorations = list(self._decorations(text, o, entries, mode))
                drawn += len(entries)
                self.child(o).decoration_layer(buffer, LAYER).replace(decorations, version=buffer.version)
            span.set("annotations", drawn)

    def _decorations(self, text: Text, o: OriginRecord, entries: Iterable[Entry],
                     mode: LabelText) -> Iterable[Decoration]:
        lines: set[int] = set()
        for e in entries:
            r = self.store.current_range(e)
            if r is None:
                continue
            face = ("annotation-current" if e.id == self.store.current
                    else "annotation-stale" if e.stale is not None else "annotation")
            shown = visible(text, r)
            yield Span(shown, face)
            line = shown.start.line
            if line not in lines:
                lines.add(line)
                yield GutterMark(line, StyledRun(GUTTER, ("annotation-gutter",)))
            label = e.annotation.label
            if label is not None and mode is not LabelText.NONE:
                at = Position(line, len(text.line(line)))
                run = StyledRun(f"  {GUTTER} [{o.origin.label}] {label}", ("annotation-label",))
                yield VirtualText(at, (run,), Placement.END_OF_LINE, cursor_line_only=mode is LabelText.CURRENT_LINE)

    # --- popups -------------------------------------------------------------------------

    def popup_text(self, e: Entry, more: int) -> tuple[str, dict[int, str]]:
        """The popup's text, wrapped to ``MAX_WIDTH``, and the follow-up each of its lines asks."""
        a = e.annotation
        lines = [f"### {a.label}", ""] if a.label else []
        lines += wrap_markdown(a.body, MAX_WIDTH).split("\n")
        if e.stale is not None:
            lines += ["", *wrap_markdown(f"_stale ({e.stale.reason}): {e.stale.detail}_", MAX_WIDTH).split("\n")]
        asks: dict[int, str] = {}
        if a.follow_ups and follow_ups_for(self.api) is not None:
            lines += ["", "Ask (RET on a line):"]
            for q in a.follow_ups:
                for row in wrap(f"{FOLLOW_UP}{q}", MAX_WIDTH, " " * len(FOLLOW_UP)):
                    asks[len(lines)] = q
                    lines.append(row)
        if more:
            lines += ["", f"(+{more} more here)"]
        return "\n".join(lines), asks

    def show(self, client: ClientContext, view: View, e: Entry, *, more: int = 0, focus: bool = False) -> View:
        """Show ``e``'s popup in ``client``, about ``view``."""
        o = self.store.records[e.key]
        child = self.child(o)
        key = (o.origin.key, client.client_id)
        with self.api.span("annotations.popup", kind=Label(e.annotation.selector.kind)), child.acting():
            b = self._buffers.get(key)
            if b is None or self.api.buffers.get(b.id) is not b:
                b = self._buffers[key] = self.api.buffers.create(POPUP_BUFFER, type=POPUP, listed=False,
                                                                 read_only=True)
            t = b.text
            end = Position(t.line_count - 1, len(t.line(t.line_count - 1)))
            text, asks = self.popup_text(e, more)
            b.apply([TextEdit(Range(Position(0, 0), end), text)])
            old = self.popups.get(client.client_id)
            if old is not None and old.float.buffer is not b:
                self.close(client.client_id)
            r = self.store.current_range(e)
            anchor = (AtPosition(view.id, r.start, Side.ABOVE) if r is not None and view.buffer.id == e.buffer
                      else AtCorner(Corner.TOP_RIGHT, view.id))
            f = client.layout.float(b, anchor, max_width=MAX_WIDTH, max_height=MAX_HEIGHT, face="annotation-float",
                                    focus=focus)
        self.popups[client.client_id] = Popup(client, e.id, view.id, f, asks)
        return f

    def popup_of(self, view: View) -> Popup | None:
        """The popup ``view`` is, if it is one."""
        return next((p for p in self.popups.values() if p.float.id == view.id), None)

    def close(self, client: ClientId) -> None:
        p = self.popups.pop(client, None)
        if p is not None and self.api.view(p.float.id) is not None:
            p.client.layout.close(p.float)

    def forget(self, ids: set[str]) -> None:
        """Close popups showing any of ``ids``."""
        for client, p in list(self.popups.items()):
            if p.entry in ids:
                self.close(client)

    def closed(self, key: str) -> None:
        """The Origin ``key`` has no annotations left: drop what was drawn for it."""
        mine = {self._buffers.pop(k).id for k in [k for k in self._buffers if k[0] == key]}
        for client, p in list(self.popups.items()):
            if p.float.buffer.id in mine:
                self.close(client)
        if (child := self._children.pop(key, None)) is not None:
            child.close()

    def is_ours(self, view: View) -> bool:
        return view.prompt or view.buffer.type.is_a(OUTLINE) or any(b is view.buffer for b in self._buffers.values())

    def work_view(self, client: ClientContext) -> View:
        """The View annotations are shown in for ``client``: the active one
        if it is in MAIN and not an outline or popup; else the most recently
        active other in MAIN."""
        layout = client.layout
        v = client.view
        if not self.is_ours(v) and layout.region_of(v) is Region.MAIN:
            return v
        v = layout.recent_view()
        if not self.is_ours(v):
            return v
        other = next((x for x in layout.views() if layout.region_of(x) is Region.MAIN
                      and not self.is_ours(x) and self.api.settings.get(FOCUSABLE, x)), None)
        return other if other is not None else v

    def cursor_moved(self, id: ViewId) -> None:
        """Open the popup of the annotation the cursor entered; close it when
        the cursor left every annotation."""
        view = self.api.view(id)
        if view is None or self.is_ours(view):
            return
        client = self.api.client_for(view)
        if client is None:
            return
        under = self.store.under(view.buffer, view.selections.main.head)
        p = self.popups.get(client.client_id)
        if not under:
            if p is not None and p.view == view.id:
                self.close(client.client_id)
            return
        if p is not None and p.view == view.id and any(e.id == p.entry for e in under):
            return
        if self.api.settings.get(POPUP_ON_CURSOR):
            self.show(client, view, under[0], more=len(under) - 1)
