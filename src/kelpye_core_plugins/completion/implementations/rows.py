"""Rows of a candidate list, shared by the prompt list and the in-buffer popup."""

from __future__ import annotations

from collections.abc import Sequence

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import Span


def render(labels: Sequence[str], details: Sequence[str], selected: int | None,
           rows: int) -> tuple[str, int | None, int]:
    """The visible window of candidates around ``selected``: its text, the
    selected row's index in it, and the index of its first candidate."""
    if not labels:
        return "", None, 0
    start = 0
    if selected is not None and selected >= rows:
        start = selected - rows + 1
    shown = range(start, min(start + rows, len(labels)))
    width = max(len(labels[i]) for i in shown)
    lines = [f"{labels[i].ljust(width)}  {details[i]}".rstrip() for i in shown]
    return "\n".join(lines), (selected - start) if selected is not None else None, start


def runs(positions: Sequence[int]) -> list[tuple[int, int]]:
    """Ascending ``positions`` as ``(start, end)`` runs of adjacent ones."""
    out: list[tuple[int, int]] = []
    for p in positions:
        if out and out[-1][1] == p:
            out[-1] = (out[-1][0], p + 1)
        else:
            out.append((p, p + 1))
    return out


def paint(api: PluginApi, buffer: Buffer, body: str, selected: int | None,
          matches: Sequence[tuple[int, Sequence[int]]]) -> None:
    """Replace ``buffer``'s text with ``body`` and draw the ``selected`` row
    and each ``(row, positions)`` of matched characters."""
    text = buffer.text
    last = text.line_count - 1
    if str(text) != body:
        buffer.apply([TextEdit(Range(Position(0, 0), Position(last, len(text.line(last)))), body)])
    text = buffer.text
    spans = []
    if selected is not None and selected < text.line_count:
        spans.append(Span(Range(Position(selected, 0), Position(selected, len(text.line(selected)))),
                          "completion-selected"))
    api.decoration_layer(buffer, "completion-selected").replace(spans, version=buffer.version)
    found = [Span(Range(Position(r, a), Position(r, z)), "completion-match")
             for r, positions in matches for a, z in runs(positions)]
    api.decoration_layer(buffer, "completion-match", priority=1).replace(found, version=buffer.version)
