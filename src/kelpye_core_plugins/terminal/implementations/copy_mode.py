"""Copy mode: a terminal's scrollback and screen as its Buffer's text, browsed in
evil's ``NORMAL``; and what a link under a cell or position reads."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import PurePosixPath

from kelpye.interfaces.runtime.terminal import LiveTerminal, TerminalState
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.embed import TermRow
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.terminal.interfaces.links import MAX_LINK_TOKEN, LinkBase, Osc8


def enter(t: LiveTerminal, view: View, at: tuple[int, int] | None = None) -> None:
    prepare(t, view, at)
    view.enter(NORMAL)


def prepare(t: LiveTerminal, view: View, at: tuple[int, int] | None = None) -> None:
    """Ready ``view`` for copy mode, with the cursor at the live screen's (row, col)
    cell ``at``, the text staying where it was drawn; else at the program's cursor."""
    snapshot = t.take_snapshot()
    view.set_embed(None)
    if snapshot is None:
        return
    if at is not None:
        view.scroll_to(snapshot.top, 0)
        view.select(SelectionSet.cursor(position(t, at)))
        return
    pos = position(t, snapshot.screen.cursor) if snapshot.screen.cursor is not None else (
        view.buffer.text.clamp(Position(snapshot.top, 0)))
    view.select(SelectionSet.cursor(pos))
    view.reveal(pos)


def position(t: LiveTerminal, at: tuple[int, int]) -> Position:
    """Where the live screen's (row, col) cell ``at`` is in the text of the last copy mode."""
    snapshot = t.snapshot
    if snapshot is None or not snapshot.lines:
        return Position(0, 0)
    row = min(max(at[0], 0), len(snapshot.lines) - 1)
    return t.buffer.text.clamp(Position(snapshot.top + row, cell_index(snapshot.lines[row], max(at[1], 0))))


def leave(t: LiveTerminal, view: View) -> None:
    check_live(t)
    view.enter(LIVE_INPUT)


def check_live(t: LiveTerminal) -> None:
    if t.state is TerminalState.ENDED:
        raise ValueError(f"{t.buffer.name}: the shell has exited; r starts a new one")


def link_base(t: LiveTerminal) -> LinkBase:
    home = t.home or PurePosixPath("/")
    return LinkBase(t.start.host, PurePosixPath(t.cwd) if t.cwd else home, home, t.host_names)


def link_input(t: LiveTerminal, at: tuple[int, int] | Position) -> tuple[str, int, Osc8 | None]:
    """What ``resolve_link`` reads at ``at``: a (row, col) cell of the live
    screen, or a Buffer position of the last copy mode. Returns the line,
    soft-wrapped rows joined, the index in it, and the OSC 8 link there.
    Raises ValueError for an OSC 8 link in copy mode on a row that has
    changed since."""
    reader, snapshot = t.reader, t.snapshot
    if reader is None:
        raise ValueError(f"{t.buffer.name}: the shell hasn't started")
    if isinstance(at, Position):
        row, index = at.line - (snapshot.top if snapshot is not None else 0), at.col
        if snapshot is None or not 0 <= row < len(snapshot.lines):  # scrollback: plain text, not joined
            text = t.buffer.text
            return (text.line(at.line) if 0 <= at.line < text.line_count else ""), index, None
        rows, pad, flags = snapshot.lines, snapshot.screen.cols, snapshot.wrapped
        wrapped: Callable[[int], bool] = lambda r: r < len(flags) and flags[r]  # noqa: E731
        linked = row < len(snapshot.screen.rows) and _linked(snapshot.screen.rows[row], cell_col(rows[row], index))
    else:
        screen = t.screen()
        row = at[0]
        if screen is None or not 0 <= row < len(screen.rows):
            return "", 0, None
        rows = tuple("".join(span.text for span in r) for r in screen.rows)
        wrapped, pad, linked = reader.wrapped, 0, True
        index = cell_index(rows[row], at[1])

    def text_of(r: int) -> str:  # a wrapped row in copy mode lost its trailing spaces
        line = rows[r]
        return line + " " * (pad - cell_width(line)) if pad and wrapped(r) else line

    first = last = row
    before = after = 0
    while first > 0 and wrapped(first - 1) and before <= MAX_LINK_TOKEN:
        first -= 1
        before += len(text_of(first))
    while last + 1 < len(rows) and wrapped(last) and after <= MAX_LINK_TOKEN:
        last += 1
        after += len(text_of(last))
    parts = [text_of(r) for r in range(first, last + 1)]
    line, index = "".join(parts), before + index
    if not linked or not 0 <= index < len(line):
        return line, index, None
    if isinstance(at, Position):
        now = reader.text(scrollback=False).split("\n")
        if row >= len(now) or now[row] != rows[row]:
            raise ValueError("the screen has changed since copy mode started; enter copy mode again")
    cells = [(r, c) for r, part in zip(range(first, last + 1), parts, strict=True) for c in _cells(part)]
    target = reader.link_at(*cells[index])
    if not target:
        return line, index, None
    lo = hi = index
    while lo > 0 and reader.link_at(*cells[lo - 1]) == target:
        lo -= 1
    while hi + 1 < len(cells) and reader.link_at(*cells[hi + 1]) == target:
        hi += 1
    return line, index, Osc8(target, line[lo:hi + 1])


def cell_index(line: str, cell: int) -> int:
    """The code-point index in ``line`` of screen column ``cell``."""
    at = index = 0
    for cluster, width in graphemes(line):
        if at + width > cell:
            return index
        at += width
        index += len(cluster)
    return index


def cell_col(line: str, index: int) -> int:
    """The screen column of code-point ``index`` in ``line``."""
    at = i = 0
    for cluster, width in graphemes(line):
        if i >= index:
            break
        at += width
        i += len(cluster)
    return at


def _cells(line: str) -> list[int]:
    """The screen column of each code point of ``line``."""
    out: list[int] = []
    at = 0
    for cluster, width in graphemes(line):
        out.extend([at] * len(cluster))
        at += width
    return out


def _linked(row: TermRow, cell: int) -> bool:
    """Whether the cell was drawn as a hyperlink."""
    at = 0
    for span in row:
        at += cell_width(span.text)
        if cell < at:
            return span.style.link
    return False
