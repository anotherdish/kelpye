"""How many Cells text takes on the grid.

The core and every Client place text with these same functions, so the
cursor, the mouse and what is drawn agree about where text is. Text is
split into extended grapheme clusters (UAX #29); each cluster takes 1 or 2
Cells, whatever its code points: a combining accent, a variation selector,
a skin tone or a flag pair never moves the text after it.

The text is already safe (``ui/client.py``, text safety): controls and
format characters have been rendered visibly, except a zero-width joiner
that joins two pictographs in Buffer text, which stays and joins them into
one cluster.

Widths come from ``wcwidth``. ``kelpye-desktop`` pins this ``kelpye`` exactly,
so both processes use one ``wcwidth`` and one Unicode version. A core on
another machine would need to send its version in ``Hello``.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from functools import lru_cache

from wcwidth import iter_graphemes, width


@lru_cache(maxsize=8192)
def _cluster_width(cluster: str) -> int:
    # A cluster of only combining marks (one that starts a run) is drawn on its own Cell.
    return min(max(width(cluster), 1), 2)


def graphemes(text: str) -> Iterator[tuple[str, int]]:
    """Each extended grapheme cluster of ``text`` with the Cells it takes, 1 or 2."""
    if text.isascii():
        for ch in text:
            yield ch, 1
        return
    for cluster in iter_graphemes(text):
        yield cluster, 1 if cluster.isascii() else _cluster_width(cluster)


def cell_width(text: str) -> int:
    """The Cells ``text`` takes."""
    if text.isascii():
        return len(text)
    return sum(w for _, w in graphemes(text))


def wrap_rows(widths: Sequence[int], spaces: Sequence[bool], width: int) -> list[tuple[int, int]]:
    """Break a line of clusters (each cluster's Cells, and whether it is a
    space) into rows of at most ``width`` Cells, as ``[start, end)`` cluster
    indices. A row breaks at the last space that fits, or at a space that
    doesn't; that one space is in no row (a View hangs it at the end of the
    row it ends), and any spaces after it start the next row. A word longer
    than ``width`` breaks mid-word. An empty line is one row.
    """
    rows: list[tuple[int, int]] = []
    start = used = 0
    for i, w in enumerate(widths):
        if used + w > width and spaces[i]:
            rows.append((start, i))
            start, used = i + 1, 0
            continue
        if used + w > width and i > start:
            space = next((j for j in range(i - 1, start, -1) if spaces[j]), None)
            rows.append((start, i if space is None else space))
            start = i if space is None else space + 1
            used = sum(widths[start:i])
        used += w
    rows.append((start, len(widths)))
    return rows


def wrap(line: str, width: int, indent: str = "") -> list[str]:
    """``line`` (one line, already safe) broken into rows of at most
    ``width`` Cells (``wrap_rows``); rows after the first start with
    ``indent``, whose Cells count against ``width``."""
    clusters = list(graphemes(line))
    if sum(w for _, w in clusters) <= width:
        return [line]
    head = list(wrap_rows([w for _, w in clusters], [c == " " for c, _ in clusters], width))
    first = "".join(c for c, _ in clusters[head[0][0]:head[0][1]])
    rest = "".join(c for c, _ in clusters[head[0][1]:]).lstrip(" ")
    if not rest:
        return [first]
    room = max(width - cell_width(indent), 1)
    tail = list(graphemes(rest))
    rows = wrap_rows([w for _, w in tail], [c == " " for c, _ in tail], room)
    return [first, *(indent + "".join(c for c, _ in tail[s:e]) for s, e in rows)]
