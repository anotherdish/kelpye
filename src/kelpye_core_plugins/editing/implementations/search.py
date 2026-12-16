"""Regular-expression search with the ``regex`` package (Apache-2.0 / PSF).

Patterns are Python syntax (VERSION0, MULTILINE), compiled once each (LRU).
Matching runs in a worker thread: ``regex`` releases the GIL while matching
an immutable ``str``, so the event loop keeps serving input, and its
``timeout`` covers the whole operation, so a pathological pattern from a
typo, a macro or an agent can't stall the core.
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Callable
from typing import Any, TypeVar

import regex

from kelpye_core_plugins.editing.interfaces import Case, FindAll, Replacements, SearchResult
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit

T = TypeVar("T")

MAX_PATTERN = 1024
FLAGS = regex.VERSION0 | regex.MULTILINE


@functools.lru_cache(maxsize=32)
def _compile(pattern: str, ignore_case: bool, reverse: bool) -> Any:
    flags = FLAGS | (regex.IGNORECASE if ignore_case else 0) | (regex.REVERSE if reverse else 0)
    return regex.compile(pattern, flags)


def compile_pattern(pattern: str, case: Case, *, reverse: bool = False, max_pattern: int = MAX_PATTERN) -> Any:
    """Raises ValueError for a pattern that is too long or doesn't compile."""
    if len(pattern) > max_pattern:
        raise ValueError(f"pattern longer than {max_pattern} characters")
    ignore = case == "ignore" or (case == "smart" and not any(ch.isupper() for ch in pattern))
    try:
        return _compile(pattern, ignore, reverse)
    except regex.error as e:
        raise ValueError(f"bad pattern: {e}") from None


class _Snapshot:
    """``str(text)`` for the newest Text searched, so a burst of searches
    over one Buffer version joins its lines once."""

    def __init__(self) -> None:
        self._text: Text | None = None
        self._string = ""

    def of(self, text: Text) -> str:
        if text is not self._text:
            self._text, self._string = text, str(text)
        return self._string


_snapshot = _Snapshot()


async def _off_loop(fn: Callable[[], T]) -> T:
    return await asyncio.to_thread(fn)


async def search(text: Text, pattern: str, start: Position, *, backward: bool, count: int, wrap: bool,
                 case: Case, timeout: float, max_pattern: int = MAX_PATTERN) -> SearchResult:
    compiled = compile_pattern(pattern, case, reverse=backward, max_pattern=max_pattern)
    s = _snapshot.of(text)
    origin = text.offset_of(text.clamp(start))

    def run() -> tuple[tuple[int, int] | None, bool]:
        deadline = time.monotonic() + timeout
        off, wrapped, found = origin, False, None
        for _ in range(max(count, 1)):
            left = max(deadline - time.monotonic(), 0.001)
            if not backward:
                m = compiled.search(s, off + 1, timeout=left) if off < len(s) else None
                if m is None and wrap:
                    m = compiled.search(s, 0, timeout=left)
                    wrapped = wrapped or m is not None
            else:
                m = compiled.search(s, 0, off, timeout=left)
                if m is None and wrap:
                    m = compiled.search(s, off, len(s), timeout=left)
                    wrapped = wrapped or m is not None
            if m is None:
                return None, wrapped
            found = (m.start(), m.end())
            off = m.start()
        return found, wrapped

    try:
        found, wrapped = await _off_loop(run)
    except TimeoutError:
        return SearchResult(None, timed_out=True)
    if found is None:
        return SearchResult(None, wrapped)
    return SearchResult(Range(text.position_at(found[0]), text.position_at(found[1])), wrapped)


async def find_all(text: Text, pattern: str, *, within: Range | None, limit: int, case: Case, timeout: float,
                   max_pattern: int = MAX_PATTERN) -> FindAll:
    compiled = compile_pattern(pattern, case, max_pattern=max_pattern)
    s = _snapshot.of(text)
    lo = text.offset_of(within.start) if within is not None else 0
    hi = text.offset_of(within.end) if within is not None else len(s)

    def run() -> tuple[list[tuple[int, int]], bool]:
        out: list[tuple[int, int]] = []
        for m in compiled.finditer(s, lo, hi, timeout=timeout):
            if m.start() == m.end():
                continue  # an empty match highlights nothing
            if len(out) >= limit:
                return out, True
            out.append((m.start(), m.end()))
        return out, False

    try:
        found, truncated = await _off_loop(run)
    except TimeoutError:
        return FindAll((), timed_out=True)
    return FindAll(tuple(Range(text.position_at(a), text.position_at(b)) for a, b in found), truncated)


async def replace(text: Text, pattern: str, template: str, *, lines: tuple[int, int], every: bool, case: Case,
                  limit: int, timeout: float, max_pattern: int = MAX_PATTERN) -> Replacements:
    compiled = compile_pattern(pattern, case, max_pattern=max_pattern)
    first, last = max(lines[0], 0), min(lines[1], text.line_count - 1)
    rows = list(text.lines(first, last + 1))

    def run() -> tuple[list[TextEdit], bool]:
        deadline = time.monotonic() + timeout
        edits: list[TextEdit] = []
        for i, line in enumerate(rows):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            for m in compiled.finditer(line, timeout=left):
                if len(edits) >= limit:
                    return edits, True
                new = m.expand(template)
                edits.append(TextEdit(Range(Position(first + i, m.start()), Position(first + i, m.end())), new))
                if not every:
                    break
        return edits, False

    try:
        edits, truncated = await _off_loop(run)
    except TimeoutError:
        return Replacements((), 0, timed_out=True)
    except (regex.error, IndexError) as e:
        raise ValueError(f"bad replacement: {e}") from None
    return Replacements(tuple(edits), len(edits), truncated)
