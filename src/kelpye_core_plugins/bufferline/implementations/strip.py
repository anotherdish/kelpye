"""The strip: the Plugin's order of tabs, and how one row of them is drawn.

``draw`` is pure, so the bar's decorator, its click map and the pick
letters all come from one computation per Frame.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from kelpye_core_plugins.bufferline.interfaces import FILTER, INSERT, PICK_LETTERS, TabState
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.cells import cell_width
from kelpye.interfaces.ui.client import safe_text
from kelpye.interfaces.ui.style import StyledRun

log = logging.getLogger("kelpye.bufferline")

FACE_OF: dict[TabState, str] = {
    "active": "bufferline-active", "visible": "bufferline-visible", "hidden": "bufferline-hidden",
}
HIDDEN = FACE_OF["hidden"]
MODIFIED = " ●"


class Strip:
    """The order of tabs: every listed Buffer, by when it opened, as moved."""

    def __init__(self, api: PluginApi, report: Callable[[str], None]) -> None:
        self._api = api
        self._report = report
        self._reported = False
        # Buffers open before the Plugin was enabled: least recently shown first.
        self.order: list[BufferId] = [b.id for b in reversed(api.buffers.all())]

    def opened(self, buffer: Buffer, current: BufferId | None) -> None:
        if not buffer.listed or buffer.id in self.order:
            return
        if self._api.settings.get(INSERT) == "after-current" and current in self.order:
            self.order.insert(self.order.index(current) + 1, buffer.id)
        else:
            self.order.append(buffer.id)

    def closed(self, buffer: BufferId) -> None:
        if buffer in self.order:
            self.order.remove(buffer)

    def filter_changed(self) -> None:
        self._reported = False

    def tabs(self) -> list[Buffer]:
        """The open Buffers that have a tab, in order (``bufferline.filter`` applied)."""
        keep = self._api.settings.get(FILTER)
        out: list[Buffer] = []
        for id in self.order:
            b = self._api.buffers.get(id)
            if b is None:
                continue
            if keep is not None:
                try:
                    if not keep(b):
                        continue
                except Exception as e:  # a broken filter keeps the tab
                    if not self._reported:
                        self._reported = True
                        log.warning("bufferline.filter raised", exc_info=e)
                        self._report(f"bufferline.filter raised {type(e).__name__}; tabs it fails on are kept")
            out.append(b)
        return out

    def swap(self, a: BufferId, b: BufferId) -> None:
        i, j = self.order.index(a), self.order.index(b)
        self.order[i], self.order[j] = b, a


@dataclass(frozen=True, slots=True)
class TabCell:
    """One tab to draw."""

    buffer: BufferId
    ordinal: int
    name: str  # as drawn: sanitized
    modified: bool
    state: TabState


@dataclass(frozen=True, slots=True)
class Hit:
    """``[start, end)`` Cells of the row that show ``buffer``: its tab, or the
    overflow count whose nearest left-out tab it is."""

    start: int
    end: int
    buffer: BufferId


@dataclass(frozen=True, slots=True)
class Drawn:
    runs: tuple[StyledRun, ...]
    hits: tuple[Hit, ...]
    letters: dict[str, BufferId]  # pick hints drawn, to the tabs they stand for

    def at(self, col: int) -> BufferId | None:
        return next((h.buffer for h in self.hits if h.start <= col < h.end), None)


def tab_cells(tabs: Sequence[Buffer], states: Callable[[Buffer], TabState]) -> list[TabCell]:
    return [TabCell(b.id, i, safe_text(b.name), b.modified, states(b)) for i, b in enumerate(tabs, 1)]


def _text(tab: TabCell, label: str) -> str:
    return f" {label} {tab.name}{MODIFIED if tab.modified else ''} "


def _left(n: int) -> str:
    return f"‹ {n} "


def _right(n: int) -> str:
    return f" {n} ›"


def window(widths: Sequence[int], width: int, active: int | None) -> tuple[int, int]:
    """The tabs ``[l, r)`` drawn in ``width`` Cells: all if they fit, else as
    many whole ones around ``active`` (default the first) as fit with the
    overflow counts."""
    n = len(widths)
    if sum(widths) <= width:
        return 0, n

    def cost(l: int, r: int) -> int:
        return (sum(widths[l:r]) + (cell_width(_left(l)) if l else 0)
                + (cell_width(_right(n - r)) if r < n else 0))

    a = active if active is not None else 0
    l, r = a, a + 1
    grew = True
    while grew:
        grew = False
        if r < n and cost(l, r + 1) <= width:
            r, grew = r + 1, True
        if l > 0 and cost(l - 1, r) <= width:
            l, grew = l - 1, True
    return l, r


def draw(tabs: Sequence[TabCell], width: int, *, picking: bool = False) -> Drawn:
    """One row of ``tabs`` in ``width`` Cells (see the contract's Drawing)."""
    active = next((i for i, t in enumerate(tabs) if t.state == "active"), None)
    l, r = window([cell_width(_text(t, str(t.ordinal))) for t in tabs], width, active)
    runs: list[StyledRun] = []
    hits: list[Hit] = []
    letters: dict[str, BufferId] = {}
    col = 0

    def put(text: str, face: str, target: BufferId | None) -> None:
        nonlocal col
        w = cell_width(text)
        runs.append(StyledRun(text, (face,)))
        if target is not None:
            hits.append(Hit(col, col + w, target))
        col += w

    if l > 0:
        put(_left(l), HIDDEN, tabs[l - 1].buffer)
    for k, tab in enumerate(tabs[l:r]):
        label = str(tab.ordinal)
        if picking and k < len(PICK_LETTERS):
            label = PICK_LETTERS[k]
            letters[label] = tab.buffer
        put(_text(tab, label), FACE_OF[tab.state], tab.buffer)
    if r < len(tabs):
        right = _right(len(tabs) - r)
        gap = width - col - cell_width(right)
        if gap > 0:
            runs.append(StyledRun(" " * gap))
            col += gap
        put(right, HIDDEN, tabs[r].buffer)
    return Drawn(tuple(runs), tuple(hits), letters)
