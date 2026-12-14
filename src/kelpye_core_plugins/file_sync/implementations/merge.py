"""A line-based three-way merge (diff3): what the Buffer's edits (mine) and
the file's new text (theirs) each changed relative to the text both started
from (base), as Chunks. Pure; the Plugin runs it off the event loop.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    """Which side changed a stretch of the base text."""

    SAME = "same"  # neither
    MINE = "mine"  # only the Buffer
    THEIRS = "theirs"  # only the file
    BOTH = "both"  # both, the same way
    CONFLICT = "conflict"  # both, differently


HUNKS = (Kind.THEIRS, Kind.CONFLICT)
"""The Kinds the user decides: the file changed them."""


@dataclass(frozen=True, slots=True)
class Chunk:
    """One stretch of a three-way merge, as lines that keep their ``\\n``.
    ``mine_line`` is where it starts in the Buffer's text.
    """

    kind: Kind
    base: tuple[str, ...]
    mine: tuple[str, ...]
    theirs: tuple[str, ...]
    mine_line: int


def lines(text: str) -> tuple[str, ...]:
    """``text`` split after each ``"\\n"``, keeping it."""
    parts = text.split("\n")
    return tuple(p + "\n" for p in parts[:-1]) + ((parts[-1],) if parts[-1] else ())


def _matches(base: Sequence[str], other: Sequence[str]) -> list[tuple[int, int, int]]:
    return [tuple(m) for m in difflib.SequenceMatcher(None, base, other, autojunk=False).get_matching_blocks()]  # type: ignore[misc]


def _stable(base: Sequence[str], mine: Sequence[str], theirs: Sequence[str]) -> list[tuple[int, int, int, int]]:
    """Base ranges that neither side changed, as ``(base_start, base_end,
    mine_start, theirs_start)``, ending with an empty one at the end of all three.
    """
    a, b = _matches(base, mine), _matches(base, theirs)
    out: list[tuple[int, int, int, int]] = []
    i = j = 0
    while i < len(a) and j < len(b):
        a_base, a_at, a_len = a[i]
        b_base, b_at, b_len = b[j]
        start, end = max(a_base, b_base), min(a_base + a_len, b_base + b_len)
        if start < end:
            out.append((start, end, a_at + start - a_base, b_at + start - b_base))
        if a_base + a_len < b_base + b_len:
            i += 1
        else:
            j += 1
    out.append((len(base), len(base), len(mine), len(theirs)))
    return out


def merge3(base: str, mine: str, theirs: str) -> list[Chunk]:
    """The three texts as consecutive Chunks covering all of them, in order."""
    bl, ml, tl = lines(base), lines(mine), lines(theirs)
    chunks: list[Chunk] = []
    bz = mz = tz = 0
    for b_start, b_end, m_start, t_start in _stable(bl, ml, tl):
        b, m, t = bl[bz:b_start], ml[mz:m_start], tl[tz:t_start]
        if b or m or t:
            if m == t:
                kind = Kind.SAME if m == b else Kind.BOTH
            elif m == b:
                kind = Kind.THEIRS
            elif t == b:
                kind = Kind.MINE
            else:
                kind = Kind.CONFLICT
            chunks.append(Chunk(kind, b, m, t, mz))
        n = b_end - b_start
        if n:
            chunks.append(Chunk(Kind.SAME, bl[b_start:b_end], ml[m_start:m_start + n], tl[t_start:t_start + n],
                                m_start))
        bz, mz, tz = b_end, m_start + n, t_start + n
    return _coalesce(chunks)


def _coalesce(chunks: list[Chunk]) -> list[Chunk]:
    """Join neighbouring SAME Chunks."""
    out: list[Chunk] = []
    for c in chunks:
        if out and c.kind is Kind.SAME and out[-1].kind is Kind.SAME:
            p = out[-1]
            out[-1] = Chunk(Kind.SAME, p.base + c.base, p.mine + c.mine, p.theirs + c.theirs, p.mine_line)
        else:
            out.append(c)
    return out


def resolve(chunks: Sequence[Chunk], take_theirs: Callable[[int], bool]) -> str:
    """The merged text: each THEIRS or CONFLICT Chunk at index ``i`` gives
    its ``theirs`` lines if ``take_theirs(i)``, else its ``mine`` lines; every
    other Chunk gives its ``mine`` lines (the Buffer's own edits are kept).
    """
    out: list[str] = []
    for i, c in enumerate(chunks):
        decided = c.kind in HUNKS and take_theirs(i)
        out.extend(c.theirs if decided else c.mine)
    return "".join(out)
