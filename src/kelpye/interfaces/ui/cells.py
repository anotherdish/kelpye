"""How many Cells text takes on the grid (ADR 0014).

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

from collections.abc import Iterator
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
