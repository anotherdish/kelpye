"""The ``editing`` Service: the pure motions and objects of ``text.py``,
search, and goal columns per View."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range, Text
from kelpye.interfaces.ui.view import View, ViewId
from kelpye_core_plugins.editing.implementations import search as _search
from kelpye_core_plugins.editing.implementations import text as _text
from kelpye_core_plugins.editing.interfaces import (
    INDENT_UNIT,
    Case,
    Editing,
    FindAll,
    Replacements,
    SearchResult,
    TextObject,
    Unit,
)

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi



def _between(low: float, high: float):  # type: ignore[no-untyped-def]
    def check(value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"must be a number from {low} to {high}")
        return float(value)

    return check


PROMPT_HISTORY: Setting[int] = Setting(
    "editing.prompt_history", int, 100, "Inputs kept per prompt label for C-p and C-n (secret prompts never).",
    read_at="global")
MAX_PATTERN: Setting[int] = Setting(
    "editing.max_pattern", int, 1024, "The longest search pattern, in code points.", read_at="global")
SEARCH_TIMEOUT: Setting[float] = Setting(
    "editing.search_timeout", float, 0.25, "Seconds one search or substitution may take before it gives up.",
    read_at="global", validate=_between(0.01, 2.0))

SETTINGS = (INDENT_UNIT, PROMPT_HISTORY, MAX_PATTERN, SEARCH_TIMEOUT)


class EditingService(Editing):
    """Implements ``kelpye_core_plugins.editing.interfaces.Editing``."""

    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._goals: dict[ViewId, tuple[SelectionSet, bool, tuple[int, ...]]] = {}

    def _limits(self) -> tuple[float, int]:
        s = self._api.settings
        return s.get(SEARCH_TIMEOUT), s.get(MAX_PATTERN)

    def move(self, text: Text, pos: Position, unit: Unit, count: int = 1, *,
             char: str | None = None, goal: int | None = None, tab: int = 8) -> Position:
        return _text.move(text, pos, Unit(unit), count, char=char, goal=goal, tab=tab)

    def object(self, text: Text, pos: Position, obj: TextObject, *, inner: bool, count: int = 1,
               char: str | None = None) -> Range | None:
        return _text.text_object(text, pos, TextObject(obj), inner=inner, count=count, char=char)

    def word_at(self, text: Text, pos: Position, *, big: bool = False) -> Range | None:
        return _text.word_at(text, pos, big=big)

    def column(self, text: Text, pos: Position, tab: int = 8) -> int:
        return _text.display_col(text.line(pos.line), pos.col, tab)

    async def search(self, text: Text, pattern: str, start: Position, *, backward: bool = False,
                     count: int = 1, wrap: bool = True, case: Case = "smart") -> SearchResult:
        timeout, max_pattern = self._limits()
        with self._api.span("editing.search") as span:
            result = await _search.search(text, pattern, start, backward=backward, count=count, wrap=wrap,
                                          case=case, timeout=timeout, max_pattern=max_pattern)
            span.set("search.timed_out", result.timed_out)
        return result

    async def find_all(self, text: Text, pattern: str, *, within: Range | None = None, limit: int = 1000,
                       case: Case = "smart") -> FindAll:
        timeout, max_pattern = self._limits()
        with self._api.span("editing.search") as span:
            result = await _search.find_all(text, pattern, within=within, limit=limit, case=case, timeout=timeout,
                                            max_pattern=max_pattern)
            span.set("search.matches", len(result.ranges))
            span.set("search.timed_out", result.timed_out)
        return result

    async def replace(self, text: Text, pattern: str, template: str, *, lines: tuple[int, int],
                      every: bool = False, case: Case = "smart", limit: int = 100_000) -> Replacements:
        timeout, max_pattern = self._limits()
        with self._api.span("editing.replace") as span:
            result = await _search.replace(text, pattern, template, lines=lines, every=every, case=case,
                                           limit=limit, timeout=timeout, max_pattern=max_pattern)
            span.set("search.matches", result.count)
            span.set("search.timed_out", result.timed_out)
        return result

    def move_rows(self, view: View, pos: Position, count: int, *, goal: int | None = None) -> Position:
        text = view.buffer.text
        pos = text.clamp(pos)
        laid = view.line_layout(pos.line)
        row, x = laid.x_of(pos.col)
        line, last = pos.line, text.line_count - 1
        while count > 0:
            step = min(count, laid.rows - 1 - row)
            row, count = row + step, count - step
            if count == 0 or line == last:
                break
            line, row, count = line + 1, 0, count - 1
            laid = view.line_layout(line)
        while count < 0:
            step = min(-count, row)
            row, count = row - step, count + step
            if count == 0 or line == 0:
                break
            line, count = line - 1, count + 1
            laid = view.line_layout(line)
            row = laid.rows - 1
        return Position(line, laid.col_at(row, x if goal is None else goal))

    def keep_visible(self, view: View) -> None:
        shown = view.visible_rows()
        if not shown:
            return
        first, last = shown[0], shown[-1]
        new = []
        for s in view.selections.selections:
            if first.start <= s.head <= last.end:
                new.append(s)
                continue
            row = first if s.head < first.start else last
            x = view.line_layout(s.head.line).x_of(s.head.col)[1]
            laid = view.line_layout(row.start.line)
            p = Position(row.start.line, laid.col_at(laid.x_of(row.start.col)[0], x))
            new.append(Selection(p, p))
        view.select(SelectionSet.of(new, view.selections.primary))

    def goals(self, view: View, *, rows: bool = False) -> tuple[int, ...] | None:
        kept = self._goals.get(view.id)
        if kept is None or kept[0] != view.selections or kept[1] != rows:
            return None
        return kept[2]

    def keep_goals(self, view: View, goals: Sequence[int], *, rows: bool = False) -> None:
        if len(self._goals) > 256:
            self._goals.clear()
        self._goals[view.id] = (view.selections, rows, tuple(goals))
