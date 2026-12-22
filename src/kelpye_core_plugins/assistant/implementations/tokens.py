"""What in a message may be a mention (``mentions``): text only, no files."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import islice

from kelpye.interfaces.runtime.content import Lines

MAX_MENTIONS = 32
MAX_PATH = 4096

_TOKEN = re.compile(r'(?<![^\s(\[{<])@(?:"(?P<quoted>[^"\n]+)"(?P<lines>#L\d{1,9}(?:-L?\d{1,9})?)?|(?P<bare>[^\s"]+))')
_LINES = re.compile(r"#L(\d{1,9})(?:-L?(\d{1,9}))?$")
_CLOSING = ".,;:!?)]}>'*_`"


@dataclass(frozen=True, slots=True)
class Token:
    """``@path`` at ``[start, end)`` of the text."""

    start: int
    end: int
    path: str
    lines: Lines | None


def _read(start: int, end: int, path: str) -> Token | None:
    lines = None
    if (m := _LINES.search(path)) is not None:
        first = int(m[1])
        last = int(m[2]) if m[2] else first
        if not 1 <= first <= last:
            return None
        path, lines = path[:m.start()], Lines(first, last)
    return Token(start, end, path, lines) if 0 < len(path) <= MAX_PATH else None


def _all(text: str) -> Iterator[tuple[Token, ...]]:
    for m in _TOKEN.finditer(text):
        if m["quoted"] is not None:
            readings = [_read(m.start(), m.end(), m["quoted"] + (m["lines"] or ""))]
        else:
            bare = m["bare"]
            readings = [_read(m.start(), m.end(), bare)]
            while len(bare) > 1 and bare[-1] in _CLOSING and len(readings) < 8:
                bare = bare[:-1]
                readings.append(_read(m.start(), m.start() + 1 + len(bare), bare))
        if any(readings):
            yield tuple(t for t in readings if t is not None)


def tokens(text: str) -> list[tuple[Token, ...]]:
    """Each possible mention in ``text``: how it may be read, best first
    (as written, then without the punctuation closing it)."""
    return list(islice(_all(text), MAX_MENTIONS * 4))


__all__ = ["MAX_MENTIONS", "Token", "tokens"]
