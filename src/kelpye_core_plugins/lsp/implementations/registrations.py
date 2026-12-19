"""Document selectors (lsp/interfaces/registrations.py).

Globs are matched by simulating their automaton over the path (each step
keeps the set of pattern positions reached), so time is bounded by
path length x pattern length: no backtracking on a server's pattern.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.lsp.implementations.sync import location_of
from kelpye_core_plugins.lsp.interfaces.registrations import MAX_ALTERNATIVES, MAX_PATTERN


def matches(selector: lsp.DocumentSelector | None, location: Location, language_id: str) -> bool:
    if selector is None:
        return True
    return any(_filter(f, location, language_id) for f in selector)


def _filter(f: lsp.DocumentFilter, location: Location, language_id: str) -> bool:
    if isinstance(f, lsp.NotebookCellTextDocumentFilter):
        return False
    if f.language is None and f.scheme is None and f.pattern is None:
        return False
    if f.language is not None and f.language != language_id:
        return False
    if f.scheme is not None and f.scheme != "file":
        return False
    return f.pattern is None or _pattern(f.pattern, location)


def _pattern(pattern: str | lsp.RelativePattern, location: Location) -> bool:
    if isinstance(pattern, str):
        return glob(pattern, str(location.path))
    base_uri = pattern.base_uri.uri if isinstance(pattern.base_uri, lsp.WorkspaceFolder) else pattern.base_uri
    base = location_of(base_uri, location.host)
    if base is None or not location.is_within(base) or location == base:
        return False
    return glob(pattern.pattern, location.path.relative_to(base.path).as_posix())


# --- globs -------------------------------------------------------------------------------------------


def glob(pattern: str, path: str) -> bool:
    """``path`` matches the LSP glob ``pattern``; False for a pattern past the bounds."""
    compiled = _compile(pattern)
    return compiled is not None and any(_run(tokens, path) for tokens in compiled)


@dataclass(frozen=True, slots=True)
class _Char:
    """One character other than ``/`` that ``accepts``."""

    accepts: Callable[[str], bool]


class _Star:
    """``*``: any characters within a segment."""


class _Any:
    """``**`` not followed by ``/``: any characters."""


class _Segments:
    """``**/``: nothing, or whole segments each ending in ``/``."""


STAR, ANY, SEGMENTS = _Star(), _Any(), _Segments()
type _Token = str | _Char | _Star | _Any | _Segments


@functools.lru_cache(maxsize=256)
def _compile(pattern: str) -> tuple[tuple[_Token, ...], ...] | None:
    if len(pattern) > MAX_PATTERN:
        return None
    alternatives = _expand(pattern)
    return None if alternatives is None else tuple(_tokens(a) for a in alternatives)


def _expand(pattern: str) -> list[str] | None:
    """``pattern`` with its ``{a,b}`` groups expanded; None past ``MAX_ALTERNATIVES``.
    An unclosed ``{`` is literal."""
    start = pattern.find("{")
    while start >= 0:
        depth, parts, last = 0, [], start + 1
        for i in range(start, len(pattern)):
            c = pattern[i]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    parts.append(pattern[last:i])
                    break
            elif c == "," and depth == 1:
                parts.append(pattern[last:i])
                last = i + 1
        else:
            start = pattern.find("{", start + 1)
            continue
        prefix, suffix = pattern[:start], pattern[i + 1:]
        out: list[str] = []
        for part in parts:
            expanded = _expand(prefix + part + suffix)
            if expanded is None or len(out) + len(expanded) > MAX_ALTERNATIVES:
                return None
            out += expanded
        return out
    return [pattern]


def _tokens(pattern: str) -> tuple[_Token, ...]:
    out: list[_Token] = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**", i):
            i += 2
            if pattern.startswith("/", i):
                out.append(SEGMENTS)
                i += 1
            else:
                out.append(ANY)
            continue
        if c == "*":
            out.append(STAR)
        elif c == "?":
            out.append(_Char(lambda _: True))
        elif c == "[" and (end := pattern.find("]", i + 2)) >= 0:
            out.append(_Char(_class(pattern[i + 1:end])))
            i = end
        else:
            out.append(c)
        i += 1
    return tuple(out)


def _class(body: str) -> Callable[[str], bool]:
    negated = body[:1] in ("!", "^")
    if negated:
        body = body[1:]
    ranges: list[tuple[str, str]] = []
    i = 0
    while i < len(body):
        if i + 2 < len(body) and body[i + 1] == "-":
            ranges.append((body[i], body[i + 2]))
            i += 3
        else:
            ranges.append((body[i], body[i]))
            i += 1
    return lambda ch: any(lo <= ch <= hi for lo, hi in ranges) is not negated


def _run(tokens: tuple[_Token, ...], path: str) -> bool:
    """Simulate the automaton: a state is (token index, inside a ``**/``)."""
    n = len(tokens)

    def closure(states: set[tuple[int, bool]]) -> set[tuple[int, bool]]:
        todo = list(states)
        while todo:
            k, inside = todo.pop()
            if k < n and not inside and isinstance(tokens[k], _Star | _Any | _Segments) and (k + 1, False) not in states:
                states.add((k + 1, False))
                todo.append((k + 1, False))
        return states

    states = closure({(0, False)})
    for c in path:
        step: set[tuple[int, bool]] = set()
        for k, inside in states:
            if k == n:
                continue
            t = tokens[k]
            if isinstance(t, str):
                if c == t:
                    step.add((k + 1, False))
            elif isinstance(t, _Char):
                if c != "/" and t.accepts(c):
                    step.add((k + 1, False))
            elif isinstance(t, _Star):
                if c != "/":
                    step.add((k, False))
            elif isinstance(t, _Any):
                step.add((k, False))
            else:
                step.add((k, True))
                if c == "/":
                    step.add((k + 1, False))
        if not step:
            return False
        states = closure(step)
    return (n, False) in states
