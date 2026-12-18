"""Drawing a Client's stack of toasts: a pure function of its live
notifications and the Plugin's settings, so the float's text, its faces and
the click map all come from one computation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.client import safe_text
from kelpye.interfaces.ui.notification import Ack, Notification, NotificationId
from kelpye.interfaces.ui.style import Face, StyledRun
from kelpye.interfaces.ui.view import Corner
from kelpye_core_plugins.notify.interfaces import LEVEL_FACES

ELLIPSIS = "…"
_BREAK = re.compile(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
_TAB = "    "


@dataclass(frozen=True, slots=True)
class Styled:
    """Code points ``[start, end)`` of ``row`` drawn in ``faces``, lowest first."""

    row: int
    start: int
    end: int
    faces: tuple[Face, ...]


@dataclass(frozen=True, slots=True)
class Stack:
    text: str
    styled: tuple[Styled, ...]
    ids: Mapping[int, NotificationId]  # row -> the notification drawn there
    origins: Mapping[int, NotificationId]  # header row -> whose origin the core draws at its column 0


@dataclass(frozen=True, slots=True)
class _Cell:
    text: str  # one grapheme cluster, sanitized
    width: int
    faces: tuple[Face, ...]


type _Row = list[_Cell]


def level_face(n: Notification) -> Face:
    return LEVEL_FACES[n.level].name.removeprefix("face.")


def shown(notifications: Iterable[Notification]) -> list[Notification]:
    """The live notifications a toast is drawn for, oldest first."""
    return [n for n in notifications if n.acknowledged is None and n.ack is not Ack.TRANSIENT]


def _cells(text: str, faces: tuple[Face, ...]) -> _Row:
    return [_Cell(g, w, faces) for g, w in graphemes(safe_text(text.replace("\t", _TAB)))]


def _lines(body: Sequence[StyledRun]) -> list[_Row]:
    """The body's lines, sanitized, each run's faces kept on its cells."""
    lines: list[_Row] = [[]]
    for run in body:
        for i, part in enumerate(_BREAK.split(run.text)):
            if i:
                lines.append([])
            lines[-1].extend(_cells(part, run.faces))
    return lines


def _wrap(line: _Row, width: int) -> list[_Row]:
    """``line`` in rows of at most ``width`` Cells, broken after the last
    space that fits, else mid-word."""
    rows: list[_Row] = []
    row: _Row = []
    used = 0
    for cell in line:
        if used + cell.width > width and cell.text == " ":
            rows.append(row)
            row, used = [], 0
            continue
        if used + cell.width > width and row:
            space = next((i for i in range(len(row) - 1, 0, -1) if row[i].text == " "), None)
            if space is None:
                rows.append(row)
                row = []
            else:
                rows.append(row[:space])
                row = row[space + 1:]
            used = sum(c.width for c in row)
        row.append(cell)
        used += cell.width
    rows.append(row)
    return rows


def _cut(row: _Row, width: int) -> _Row:
    """``row`` ending in ``…``, within ``width`` Cells."""
    out = list(row)
    while out and (sum(c.width for c in out) + 1 > width or out[-1].text == " "):
        out.pop()
    return [*out, _Cell(ELLIPSIS, 1, ())]


def _fit(row: _Row, width: int) -> _Row:
    return row if sum(c.width for c in row) <= width else _cut(row, width)


def origin_width(n: Notification) -> int:
    """Cells the core's ``OriginLabel`` takes: `` {origin} ``."""
    return cell_width(safe_text(n.origin)) + 2


def _header(n: Notification, width: int) -> _Row:
    """The title after the origin; the core draws the origin itself."""
    room = max(width - origin_width(n), 1)
    return _fit(_cells(f" {n.title}", ()), room) if n.title is not None else []


def _body(n: Notification, width: int, max_lines: int) -> list[_Row]:
    if not n.body:
        return []
    rows = [r for line in _lines(n.body) for r in _wrap(line, width)]
    if len(rows) <= max_lines:
        return rows
    kept = rows[:max_lines]
    kept[-1] = _cut(kept[-1], width)
    return kept


def _toast(n: Notification, width: int, max_lines: int) -> list[_Row]:
    return [_header(n, width), *_body(n, width, max_lines)]


def render(
    notifications: Iterable[Notification], *, corner: Corner, max_visible: int, width: int, max_lines: int,
) -> Stack:
    """The stack for ``notifications`` (oldest first, as ``history`` gives
    them): each shown one's toast, newest nearest ``corner``, at most
    ``max_visible``, then ``+N more`` farthest from it; one blank row
    between toasts. Every row is padded to ``width`` Cells."""
    live = shown(notifications)
    newest = live[::-1][:max_visible]
    more = len(live) - len(newest)
    blocks: list[tuple[Notification | None, list[_Row]]] = []
    for i, n in enumerate(newest):
        if i:
            blocks.append((None, [[]]))
        blocks.append((n, _toast(n, width, max_lines)))
    if more:
        blocks.append((None, [_fit(_cells(f"+{more} more", ()), width)]))
    if corner in (Corner.BOTTOM_LEFT, Corner.BOTTOM_RIGHT):
        blocks.reverse()

    lines: list[str] = []
    styled: list[Styled] = []
    ids: dict[int, NotificationId] = {}
    origins: dict[int, NotificationId] = {}
    for n, rows in blocks:
        face = level_face(n) if n is not None else None
        for i, row in enumerate(rows):
            r = len(lines)
            reserved = origin_width(n) if n is not None and i == 0 else 0
            text = ""
            runs: list[Styled] = []
            for cell in row:
                if cell.faces:
                    runs.append(Styled(r, len(text), len(text) + len(cell.text), cell.faces))
                text += cell.text
            text += " " * max(0, width - reserved - cell_width(text))
            if face is not None:
                styled.append(Styled(r, 0, len(text), (face,)))
            styled.extend(_merge(runs))
            if n is not None:
                ids[r] = n.id
                if i == 0:
                    origins[r] = n.id
            lines.append(text)
    return Stack("\n".join(lines), tuple(styled), ids, origins)


def _merge(styled: list[Styled]) -> list[Styled]:
    """Neighbouring ranges with the same faces as one."""
    out: list[Styled] = []
    for s in styled:
        last = out[-1] if out else None
        if last is not None and (last.row, last.end, last.faces) == (s.row, s.start, s.faces):
            out[-1] = Styled(s.row, last.start, s.end, s.faces)
        else:
            out.append(s)
    return out
