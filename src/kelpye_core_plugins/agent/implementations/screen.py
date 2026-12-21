"""``agent-screen-get``'s renderer: a Frame as text an agent can read.

A pure function of the Frame and what the Frame doesn't carry about each
View (its Buffer and Selections), so it is pinned by golden tests. Every
string passes the Wire's text-safety rules (``client.safe_text``).

Each View is a block, in draw order (Views, Bars, floats, Echo Area): a
header with the View's id, Buffer, geometry, focus and Key State; its
Selections, 1-based ``line:col``, ``anchor-head`` for a range and ``*`` on
the primary when there are several; then one row per drawn line,
``<screen row> <label> <mark>|<gutter and text>``, where the mark ``>`` is the row
holding the cursor; then the mode line and the Embeds placed in it. Rows
drawing a Buffer line are labelled ``L<n>``, 1-based; a wrapped line's
further rows ``L<n>.<k>``, its k-th row (``ui.wrap``); rows the core draws
have no label.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.ui.client import Bar, Frame, Line, Rect, Run, ViewFrame, safe_text
from kelpye.interfaces.ui.keymap import format_keys
from kelpye.interfaces.ui.view import ViewId


@dataclass(frozen=True, slots=True)
class ViewInfo:
    """What the Frame doesn't say about a View."""

    buffer_id: str
    buffer_name: str
    key_state: str | None = None
    selections: SelectionSet | None = None
    top: tuple[int, int] = (0, 0)  # the View's (top_line, top_row): the first Line's row within its Buffer line


def render_screen(frame: Frame, views: Mapping[ViewId, ViewInfo]) -> str:
    out: list[str] = []
    for vf in frame.views:
        out += _view("view", vf, frame, views.get(vf.view))
    for bar in frame.bars:
        out += _bar(bar)
    for vf in frame.floats:
        out += _view("float", vf, frame, views.get(vf.view))
    out += _view("echo", frame.echo, frame, views.get(frame.echo.view))
    if frame.pass_through is not None:
        p = frame.pass_through
        escape = ", ".join(format_keys((c,)) for c in p.escape) or "C-g"
        out.append(f"pass-through: keys go to embed {p.embed} in view {p.view}; {escape} ends it")
    return "\n".join(out) + "\n"


def _view(kind: str, vf: ViewFrame, frame: Frame, info: ViewInfo | None) -> list[str]:
    a = vf.area
    head = f"[{kind} {vf.view}] "
    if info is None:
        head += "buffer ?"
    else:
        head += f'buffer "{safe_text(info.buffer_name)}" ({info.buffer_id})'
    head += f" at {_geometry(a)}"
    if vf.view == frame.active:
        head += ", active"
    if info is not None and info.key_state:
        head += f", state {info.key_state}"
    out = [head]
    if info is not None and info.selections is not None:
        out.append("  selections: " + _selections(info.selections))
    cursor_row = frame.cursor.row if frame.cursor is not None and vf.view == frame.active else None
    labels = _labels(vf.lines, info.top if info is not None else (0, 0))
    width = max(map(len, labels), default=0)
    labels = [f"{label:<{width}} " if width else "" for label in labels]
    blank = " " * (width + 1) if width else ""
    for line, label in zip(vf.lines, labels):
        row = vf.text.top + line.row
        mark = ">" if row == cursor_row else " "
        text = safe_text(_text(line.gutter), buffer_text=True) + safe_text(_text(line.runs), buffer_text=True)
        out.append(f"{row:>4} {label}{mark}|{text.rstrip()}")
    if vf.mode_line is not None:
        out.append(f"{a.top + a.height - 1:>4} {blank}=|{safe_text(_text(vf.mode_line)).rstrip()}")
    for e in vf.embeds:
        out.append(f"  embed {e.embed} at {_geometry(e.area)}")
    return out


def _labels(lines: Sequence[Line], top: tuple[int, int]) -> list[str]:
    """Each Line's label: consecutive Lines of one ``number`` are rows of one
    wrapped Buffer line, counted from ``top``'s row for the top line."""
    out: list[str] = []
    prev, k = None, 0
    for line in lines:
        k = k + 1 if line.number == prev else top[1] if not out and line.number == top[0] else 0
        prev = line.number
        out.append("" if line.number < 0 else f"L{line.number + 1}.{k}" if k else f"L{line.number + 1}")
    return out


def _bar(bar: Bar) -> list[str]:
    text = safe_text(_text(bar.runs)).strip()
    return [f"[bar] at {_geometry(bar.area)}: {text}"] if text else []


def _geometry(r: Rect) -> str:
    return f"row {r.top} col {r.left}, {r.width}x{r.height}"


def _text(runs: Sequence[Run]) -> str:
    return "".join(r.text for r in runs)


def _selections(s: SelectionSet) -> str:
    many = len(s.selections) > 1
    return ", ".join(("*" if many and i == s.primary else "") + _selection(sel) for i, sel in enumerate(s.selections))


def _selection(s: Selection) -> str:
    anchor = f"{s.anchor.line + 1}:{s.anchor.col + 1}"
    return anchor if s.anchor == s.head else f"{anchor}-{s.head.line + 1}:{s.head.col + 1}"
