"""Rectangles and rows for one Client (ui/view.py, ui/client.py).

``compute(client)`` lays out the screen; it reads state but changes
nothing, so ``View.height`` and ``View.width`` can use it before any Frame
exists.

- The screen is the Client's size (at most ``MAX_COLS`` by ``MAX_ROWS``)
  minus one Echo Area row. The Container tree is inset from it by
  ``ui.view.margin``; Floating Views use the whole screen.
- A View in the tree has a mode line as its last row, unless
  ``ui.show_mode_line`` is off. Neighbouring children of a split are
  ``ui.view.gap`` apart (``Gap``), narrowed so each child keeps a cell.
- View chrome (ui/chrome.py): ``ui.view.padding`` insets a View's text
  area from what its header rows and mode line leave, shrunk so the text
  keeps at least one column and row. A tree View's header rows keep the
  area's full width; a Floating View's sit inside its padding, above its
  text, since they are drawn as its Lines. ``ui.view.chrome`` off drops
  padding.
- ``Cells`` sizes come first, then ``Share`` weights; Shares shrink first.
- A TABBED Container has one row of tabs and a STACKED one a title row per
  child, above the focused child, which is the only one shown.
- A zoomed Container (``Layout.zoom``) lays out only its focused child:
  a split keeps its dedicated leaves beside it, and the focused child
  takes all the rest; a TABBED or STACKED one draws no tab or title rows.
- A View showing a Terminal has no gutter: the screen fills its text area.
- Header rows are drawn by the core at the top of a View, outside its text
  and Embeds: the owner label of a View without a mode line, the
  Pass-through row, and a Browser's address row. (A tree View with a mode
  line shows its label at the start of it instead.)
- Floats are as large as their content (gutter and header rows included)
  up to their maxima, plus twice their padding, up to the screen, or as
  large as allowed with an Embed set; an axis with a fixed size (cells, or
  a fraction of the anchor's base) has that size, clamped to the screen. A
  float is moved in to stay on screen. A float whose anchor View isn't
  shown (behind a tab or a zoom) is hidden. An ``AtPosition`` float sits
  on the row below (or above) its position's cell, starting at its column,
  on the other side if the asked one lacks room and the other has more;
  it's hidden while the position is scrolled out of its View. A ``Beside``
  float sits right of its View's whole box, ``row`` rows down, or left of
  it if the right lacks room and the left has more.

A View's gutter is as wide as its GutterMarks want (``View.gutter_width``,
set by the Frame builder, since view decorators run only while a Frame is
built), up to half the View's width (``clamp_gutter``). The Frame builder
collects each View's Decorations before it lays out the Frame, so a
float's size uses the gutter that Frame draws.

Rows: a View's text area shows, from ``top_line``/``top_row`` down, each
line's text rows (``layout_line``: one unless ``ui.wrap`` breaks it)
followed by the rows its EmbedBlocks reserve (``walk``).
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kelpye.implementations.textsafe import TAB, sanitize, units
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.cells import cell_width, wrap_rows
from kelpye.interfaces import core_settings
from kelpye.interfaces.ui.client import MAX_COLS, MAX_ROWS, Rect
from kelpye.interfaces.ui.embed import Browser, Terminal
from kelpye.interfaces.ui.view import (
    AtCenter,
    AtCorner,
    AtPosition,
    Beside,
    Cells,
    Corner,
    Mode,
    Share,
    Side,
    ViewId,
    Wrap,
)

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.decorations import Block
    from kelpye.implementations.core.layout import _Node
    from kelpye.implementations.core.owners import Owner
    from kelpye.implementations.core.view import ViewImpl

LABEL, PASS_THROUGH, BROWSER = "label", "pass-through", "browser"


@dataclass(frozen=True, slots=True)
class ViewBox:
    area: Rect  # the whole View: header rows, padding, text area and mode line
    text: Rect  # the rows that show lines and Embeds, gutter included
    gutter_width: int = 0
    mode_line: bool = False
    headers: tuple[str, ...] = ()  # header rows, from ``head.top`` down
    head: Rect | None = None  # where the header rows are drawn (None: none)
    lines_at: Rect | None = None  # ``ViewFrame.text``, which ``Line.row`` counts from; None: ``text``

    @property
    def origin(self) -> Rect:
        return self.lines_at if self.lines_at is not None else self.text


@dataclass(frozen=True, slots=True)
class Gap:
    """Space a split leaves between two children; ``columns`` for SPLIT_H."""

    area: Rect
    columns: bool


@dataclass(frozen=True, slots=True)
class Title:
    """A tab row (``index`` None: one tab per child) or one child's title row."""

    area: Rect
    node: _Node
    index: int | None


@dataclass(frozen=True, slots=True)
class Geometry:
    views: dict[ViewId, ViewBox]
    titles: tuple[Title, ...]
    gaps: tuple[Gap, ...]
    echo: Rect


# --- measuring text --------------------------------------------------------------------


def tab_width(view: ViewImpl) -> int:
    return view.core.settings.get(core_settings.TAB_WIDTH, view)


def joins_emoji(view: ViewImpl) -> bool:
    """Whether emoji may join in ``view``'s text (``textsafe``): in Buffer
    text, and not in a prompt's input.
    """
    return view.buffer is not view.client.prompt_buffer


def _plain(s: str) -> bool:
    return s.isascii() and s.isprintable()


def display_col(line: str, col: int, tab: int, join_emoji: bool = True) -> int:
    """The cell column at which code point ``col`` of ``line`` is drawn,
    ignoring Virtual Text. A code point inside a grapheme cluster is drawn
    where its cluster starts.
    """
    if _plain(line[:col]):
        return col
    x = 0
    for u in units(line, join_emoji):
        if u.end > col:
            break
        x += tab - x % tab if u.text == TAB else u.width
    return x


def display_width(line: str, tab: int, cap: int, join_emoji: bool = True) -> int:
    """Cells ``line`` takes, counting no further than ``cap``."""
    if _plain(line):
        return min(len(line), cap)
    x = 0
    for u in units(line, join_emoji):
        x += tab - x % tab if u.text == TAB else u.width
        if x >= cap:
            return cap
    return x


def col_at(line: str, x: int, tab: int, join_emoji: bool = True) -> int:
    """The code point of ``line`` drawn at cell column ``x``: the start of
    the cluster covering it, or the line's end past its last cell.
    Virtual Text isn't counted.
    """
    if _plain(line):
        return min(max(x, 0), len(line))
    left = 0
    for u in units(line, join_emoji):
        right = left + (tab - left % tab if u.text == TAB else u.width)
        if x < right:
            return u.start
        left = right
    return len(line)


# --- laying out a line -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LaidLine:
    """Implements ``LineLayout``: a line broken into rows (``layout_line``).

    The line is a run of units, each a ``textsafe.Unit`` or one inline
    Virtual Text, at cell ``x`` of the unbroken line. Row ``r`` holds units
    ``[first[r], first[r + 1])``; ``starts[r]`` is its first column and
    ``lefts[r]`` its first cell. ``cols`` is None for a plain line that
    doesn't wrap: there a column is its cell.
    """

    length: int  # the line's code points
    wraps: bool  # laid out with ``ui.wrap`` on, even if it fits one row
    starts: tuple[int, ...]
    lefts: tuple[int, ...]
    first: tuple[int, ...]
    cols: tuple[int, ...] | None  # each unit's column; Virtual Text: the column it precedes
    xs: tuple[int, ...]  # each unit's first cell, then the line's width
    text_units: tuple[int, ...]  # indices of the units that are text, not Virtual Text
    text_cols: tuple[int, ...]  # their columns

    @property
    def rows(self) -> int:
        return len(self.starts)

    def _row(self, r: int) -> int:
        return min(max(r, 0), len(self.starts) - 1)

    def span(self, row: int) -> tuple[int, int]:
        r = self._row(row)
        return self.starts[r], self.starts[r + 1] if r + 1 < len(self.starts) else self.length

    def x_of(self, col: int) -> tuple[int, int]:
        if self.cols is None:
            return 0, min(max(col, 0), self.length)
        if col >= self.length:
            unit = len(self.xs) - 1
        else:
            unit = self.text_units[bisect_right(self.text_cols, col) - 1]
        r = bisect_right(self.first, unit) - 1
        return r, self.xs[unit] - self.lefts[r]

    def col_at(self, row: int, x: int) -> int:
        if self.cols is None:
            return min(max(x, 0), self.length)
        r = self._row(row)
        a = self.first[r]
        b = self.first[r + 1] if r + 1 < len(self.first) else len(self.cols)
        at = self.lefts[r] + max(x, 0)
        if a < b:
            unit = bisect_right(self.xs, at, a, b) - 1
            if at < self.xs[unit + 1]:
                return self.cols[unit]
        if r + 1 == len(self.first):
            return self.length
        last = bisect_left(self.text_units, b) - 1  # the row's last text unit, if any
        return self.cols[self.text_units[last] if last >= 0 and self.text_units[last] >= a else b - 1]

    def cells(self, row: int, width: int, left_col: int) -> tuple[int, int]:
        """The ``[a, b)`` cells of the unbroken line that ``row`` draws in a
        text area ``width`` cells wide. Unwrapped, that is from ``left_col``.
        Wrapped, a hanging space past ``width`` and Virtual Text at the end
        of the line are cut off.
        """
        if not self.wraps:
            return left_col, left_col + width
        r = self._row(row)
        a = self.lefts[r]
        return a, min(self.lefts[r + 1], a + width) if r + 1 < len(self.lefts) else a + width


def layout_line(text: str, wrap: Wrap, width: int, tab: int,
                inline: Sequence[tuple[int, int]] = (), join_emoji: bool = True) -> LaidLine:
    """``text`` laid out in rows of ``width`` cells by ``wrap``. ``inline``
    is the ``(col, cells)`` of each inline Virtual Text, in order: each is
    one unbreakable unit, drawn before the cluster that ``col`` falls in.
    Tab stops count from the line's first cell, whatever row a tab is on.
    """
    n = len(text)
    if wrap is Wrap.OFF and not inline and _plain(text):
        return LaidLine(n, False, (0,), (0,), (0,), None, (0, n), (), ())
    drawn = units(text, join_emoji)
    unit_starts = [u.start for u in drawn]
    # Each Virtual Text goes before the unit its column falls in, or at the end.
    before = sorted(((bisect_right(unit_starts, c) - 1 if c < n else len(drawn), cells)
                     for c, cells in inline if cells > 0), key=lambda b: b[0])
    cols: list[int] = []
    xs: list[int] = []
    spaces: list[bool] = []
    text_units: list[int] = []
    x = v = 0
    for i in range(len(drawn) + 1):
        col = drawn[i].start if i < len(drawn) else n
        while v < len(before) and before[v][0] <= i:
            cols.append(col)
            xs.append(x)
            spaces.append(False)
            x += before[v][1]
            v += 1
        if i == len(drawn):
            break
        u = drawn[i]
        text_units.append(len(cols))
        cols.append(col)
        xs.append(x)
        spaces.append(u.text == " ")
        x += tab - x % tab if u.text == TAB else u.width
    xs.append(x)
    if wrap is Wrap.OFF:
        first = [0]
    else:
        widths = [b - a for a, b in zip(xs, xs[1:])]
        rows = wrap_rows(widths, spaces if wrap is Wrap.WORD else [False] * len(widths), max(width, 1))
        if len(rows) > 1 and rows[-1][0] == len(widths):  # a space breaking the last row hangs instead
            rows.pop()
        first = [a for a, _ in rows]
    k = len(cols)
    return LaidLine(n, wrap is not Wrap.OFF, tuple(cols[f] if f < k else n for f in first),
                    tuple(xs[f] for f in first), tuple(first), tuple(cols), tuple(xs), tuple(text_units),
                    tuple(cols[u] for u in text_units))


def layouter(view: ViewImpl, width: int) -> Callable[[int], LaidLine]:
    """Lays out ``view``'s lines in a text area ``width`` cells wide, each
    line once per call. Inline Virtual Text counts as the latest Frame drew
    it (``view.inline_cells``). The prompt View never wraps.
    """
    wrap = Wrap.OFF if view.is_prompt else view.core.settings.get(core_settings.WRAP, view)
    tab, join, text, inline = tab_width(view), joins_emoji(view), view.buffer.text, view.inline_cells
    memo: dict[int, LaidLine] = {}

    def lay(line: int) -> LaidLine:
        laid = memo.get(line)
        if laid is None:
            laid = memo[line] = layout_line(text.line(line), wrap, width, tab, inline.get(line, ()), join)
        return laid

    return lay


# --- rows -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """One row of a View's text area: text row ``offset`` of a line
    (``block`` None), or row ``offset`` of one of its EmbedBlocks (header
    row included).
    """

    line: int
    block: Block | None = None
    offset: int = 0


def reserved(blocks: dict[int, list[Block]], line: int) -> int:
    return sum(b.total for b in blocks.get(line, ()))


def _rows_of(line: int, text_rows: int, blocks: dict[int, list[Block]], skip: int) -> Iterator[Row]:
    for k in range(skip, text_rows):
        yield Row(line, None, k)
    skip = max(skip - text_rows, 0)
    for block in blocks.get(line, ()):
        if skip >= block.total:
            skip -= block.total
            continue
        for offset in range(skip, block.total):
            yield Row(line, block, offset)
        skip = 0


def walk(view: ViewImpl, blocks: dict[int, list[Block]], height: int,
         lay: Callable[[int], LaidLine]) -> list[Row]:
    """The rows ``view`` shows in a text area ``height`` rows high, its
    lines laid out by ``lay``."""
    out: list[Row] = []
    count = view.buffer.text.line_count
    line = view.top_line
    skip = min(view.top_row, lay(line).rows + reserved(blocks, line) - 1)
    while len(out) < height and line < count:
        for row in _rows_of(line, lay(line).rows, blocks, skip):
            out.append(row)
            if len(out) >= height:
                break
        line, skip = line + 1, 0
    return out


def position_at(view: ViewImpl, rows: Sequence[Row], lay: Callable[[int], LaidLine], row: int, x: int) -> Position:
    """The Buffer position drawn at ``x`` cells into ``row`` of ``rows``
    (``walk``). An EmbedBlock's row counts as its line's last text row; a
    row below the text is the Buffer's end.
    """
    text = view.buffer.text
    if row >= len(rows):
        return text.clamp(Position(text.line_count, 0))
    r = rows[max(row, 0)] if rows else Row(view.top_line)
    laid = lay(r.line)
    k = r.offset if r.block is None else laid.rows - 1
    return Position(r.line, laid.col_at(k, x + (0 if laid.wraps else view.left_col)))


def cell_of(rows: Sequence[Row], lay: Callable[[int], LaidLine], pos: Position, width: int,
            left_col: int) -> tuple[int, int] | None:
    """The row of ``rows`` and the cell in a text area ``width`` cells wide
    where ``pos`` is drawn, or None while it's scrolled out. Wrapped, a
    position past the last cell (after a hanging space) shows in the last.
    """
    laid = lay(pos.line)
    k, x = laid.x_of(pos.col)
    i = next((i for i, r in enumerate(rows) if r.line == pos.line and r.block is None and r.offset == k), None)
    if i is None:
        return None
    if laid.wraps:
        return i, min(x, max(width, 1) - 1)
    x -= left_col
    return (i, x) if 0 <= x < width else None


# --- labels ----------------------------------------------------------------------------


def owners_of(view: ViewImpl) -> tuple[Owner, ...]:
    """The labelled owners that opened ``view``, made its Buffer or made
    its Embed, each once: its sub-owners, whose labels it shows and whose
    Agent Session may style it (ui/chrome.py).
    """
    out: list[Owner] = []
    embed = view.embed
    for owner in (view.opener, view.buffer.owner_, embed.owner_ if embed is not None else None):
        if owner is not None and owner.label is not None and all(o is not owner for o in out):
            out.append(owner)
    return tuple(out)


def labels_of(view: ViewImpl) -> tuple[str, ...]:
    """The Owner Labels of ``owners_of(view)``, each once."""
    return tuple(dict.fromkeys(o.label for o in owners_of(view) if o.label is not None))


def label_text(view: ViewImpl) -> str:
    """The label row or mode-line prefix drawn for ``view`` (empty if none)."""
    labels = labels_of(view)
    return sanitize(" " + " ".join(labels) + " ") if labels else ""


def has_mode_line(view: ViewImpl, *, is_float: bool) -> bool:
    """Floats never have one; a tree View unless ``ui.show_mode_line`` is off."""
    return not is_float and view.core.settings.get(core_settings.SHOW_MODE_LINE, view)


def headers_of(view: ViewImpl, *, is_float: bool) -> tuple[str, ...]:
    out: list[str] = []
    if not has_mode_line(view, is_float=is_float) and labels_of(view):
        out.append(LABEL)  # where else the mode line would show it
    passing = view.client.keyboard.passing_through
    if passing is not None and passing.view == view.id:
        out.append(PASS_THROUGH)
    if view.embed is not None and isinstance(view.embed.content, Browser):
        out.append(BROWSER)
    return tuple(out)


# --- layout -----------------------------------------------------------------------------


def compute(client: ClientState) -> Geometry:
    width = min(max(client.size[0], 0), MAX_COLS)
    height = min(max(client.size[1], 0), MAX_ROWS)
    screen = Rect(0, 0, width, max(height - 1, 0))
    settings = client.core.settings
    mx, my = settings.get(core_settings.VIEW_MARGIN)
    mx, my = min(mx, screen.width // 2), min(my, screen.height // 2)
    tree = Rect(my, mx, screen.width - 2 * mx, screen.height - 2 * my)
    g = _Layout(settings.get(core_settings.VIEW_GAP))
    layout = client.layout
    g.place(layout.root_node, tree)
    for f in layout.floats():
        box = _float(f, screen, g.views)
        if box is not None:
            g.views[f.id] = box
    echo = Rect(max(height - 1, 0), 0, width, 1 if height > 0 else 0)
    if layout.prompt_view is not None:
        g.views[layout.prompt_view.id] = ViewBox(echo, echo)
    return Geometry(g.views, tuple(g.titles), tuple(g.gaps), echo)


def _split(total: int, sizes: list[object]) -> list[int]:
    total = max(total, 0)
    fixed = [max(s.n, 0) if isinstance(s, Cells) else 0 for s in sizes]
    left = total - sum(fixed)
    if left < 0:  # Cells shrink once Shares have nothing left
        scale = total / max(sum(fixed), 1)
        fixed = [int(n * scale) for n in fixed]
        left = total - sum(fixed)
    weights = [max(s.weight, 0.0) if isinstance(s, Share) else 0.0 for s in sizes]
    wsum = sum(weights)
    out, used = [], 0
    for n, w in zip(fixed, weights):
        share = int(left * w / wsum) if wsum else 0
        out.append(n + share)
        used += n + share
    if out:  # rounding leftovers go to the last Share child (or the last child)
        idx = max((i for i, w in enumerate(weights) if w), default=len(out) - 1)
        out[idx] += total - used
    return out


def clamp_gutter(wanted: int, width: int) -> int:
    """The gutter drawn in a View ``width`` cells wide: at most half of it."""
    return min(wanted, width // 2 if width > 1 else width)


def padding_of(view: ViewImpl) -> tuple[int, int]:
    """``ui.view.padding`` as set, or none with ``ui.view.chrome`` off."""
    settings = view.core.settings
    if not settings.get(core_settings.VIEW_CHROME, view):
        return 0, 0
    return settings.get(core_settings.VIEW_PADDING, view)


def _box(view: ViewImpl, area: Rect, *, is_float: bool) -> ViewBox:
    headers = headers_of(view, is_float=is_float)
    mode_line = area.height > 0 and has_mode_line(view, is_float=is_float)
    top = min(len(headers), area.height)
    bottom = 1 if mode_line else 0
    px, py = padding_of(view)
    inner = area.height - top - bottom
    px = min(px, max((area.width - 1) // 2, 0))  # the text keeps a column and a row
    py = min(py, max((inner - 1) // 2, 0))
    if is_float:  # header rows are Lines, so inside the padding, just above the text
        head_top, text_top = area.top + py, area.top + py + top
    else:
        head_top, text_top = area.top, area.top + top + py
    text = Rect(text_top, area.left + px, area.width - 2 * px, max(inner - 2 * py, 0))
    head = lines_at = None
    if top and is_float:  # a float's header rows are its Lines
        head = Rect(head_top, text.left, text.width, top)
        lines_at = Rect(head_top, text.left, text.width, top + text.height)
    elif top:
        head = Rect(head_top, area.left, area.width, top)
    terminal = view.embed is not None and isinstance(view.embed.content, Terminal)  # drawn edge to edge
    gutter = 0 if terminal else clamp_gutter(getattr(view, "gutter_width", 0), text.width)
    return ViewBox(area, text, gutter, mode_line, headers[:top], head, lines_at)


class _Layout:
    def __init__(self, gap: tuple[int, int]) -> None:
        self.gap = gap
        self.views: dict[ViewId, ViewBox] = {}
        self.titles: list[Title] = []
        self.gaps: list[Gap] = []

    def place(self, node: _Node, area: Rect) -> None:
        if node.view is not None:
            self.views[node.view.id] = _box(node.view, area, is_float=False)
            return
        if node.mode in (Mode.TABBED, Mode.STACKED):
            if node.zoomed:
                self.place(node.children[node.focused], area)
                return
            if node.mode is Mode.TABBED:
                n = min(1, area.height)
                if n:
                    self.titles.append(Title(Rect(area.top, area.left, area.width, 1), node, None))
            else:
                n = min(len(node.children), area.height)
                for i in range(n):
                    self.titles.append(Title(Rect(area.top + i, area.left, area.width, 1), node, i))
            inner = Rect(area.top + n, area.left, area.width, max(area.height - n, 0))
            self.place(node.children[node.focused], inner)
            return
        horizontal = node.mode is Mode.SPLIT_H
        # The zoomed child takes a Share, so a Cells size can't leave the rest to a kept bar.
        shown = [(c, Share() if node.zoomed and i == node.focused else s)
                 for i, (c, s) in enumerate(zip(node.children, node.sizes)) if not node.zoomed or node.kept(i)]
        k = len(shown)
        total = area.width if horizontal else area.height
        gap = self.gap[0] if horizontal else self.gap[1]
        if k > 1:  # narrowed so each child keeps a cell
            gap = min(gap, max(total - k, 0) // (k - 1))
        else:
            gap = 0
        lengths = _split(total - gap * (k - 1), [s for _, s in shown])
        offset = 0
        for i, ((child, _), n) in enumerate(zip(shown, lengths)):
            if horizontal:
                self.place(child, Rect(area.top, area.left + offset, n, area.height))
            else:
                self.place(child, Rect(area.top + offset, area.left, area.width, n))
            offset += n
            if gap and i < k - 1:
                self.gaps.append(Gap(Rect(area.top, area.left + offset, gap, area.height) if horizontal
                                     else Rect(area.top + offset, area.left, area.width, gap), horizontal))
                offset += gap


def _float(view: ViewImpl, screen: Rect, views: dict[ViewId, ViewBox]) -> ViewBox | None:
    anchor = view.anchor
    base = screen  # what a fraction, a corner or the centre refers to
    anchor_area = screen
    if anchor is not None and anchor.view is not None:
        anchor_box = views.get(anchor.view)
        if anchor_box is None:
            return None
        base, anchor_area = anchor_box.text, anchor_box.area
    at: tuple[int, int] | None = None
    if isinstance(anchor, AtPosition):
        at = _position_cell(view, anchor, base)
        if at is None:
            return None
    fixed_w = _extent(view.fixed_width, base.width, screen.width)
    fixed_h = _extent(view.fixed_height, base.height, screen.height)
    max_w = fixed_w if fixed_w is not None else min(view.max_width or screen.width, screen.width)
    max_h = fixed_h if fixed_h is not None else min(view.max_height or screen.height, screen.height)
    headers = headers_of(view, is_float=True)
    gutter = getattr(view, "gutter_width", 0)
    px, py = padding_of(view)
    if view.embed is not None:
        w, h = max_w, max_h
    else:
        w, h = max_w, max_h
        if fixed_w is None or fixed_h is None:
            text = view.buffer.text
            if fixed_w is None:
                tab = tab_width(view)
                first = view.top_line
                widest = max(
                    (display_width(s, tab, max_w, joins_emoji(view)) for s in text.lines(first, first + max(max_h, 1))),
                    default=0,
                )
                if LABEL in headers:  # the label row is as wide as the label, so it can't be cut
                    widest = max(widest, cell_width(label_text(view)) - gutter)
                w = min(min(max(widest + gutter, 1), max_w) + 2 * px, screen.width)
            if fixed_h is None:
                blocks = view.core.decorations.blocks(view)
                rows = text.line_count + sum(b.total for bs in blocks.values() for b in bs)
                h = min(min(rows + len(headers), max_h) + 2 * py, screen.height)
    if isinstance(anchor, AtCorner):
        top = base.top if anchor.corner in (Corner.TOP_LEFT, Corner.TOP_RIGHT) else base.top + base.height - h
        left = base.left if anchor.corner in (Corner.TOP_LEFT, Corner.BOTTOM_LEFT) else base.left + base.width - w
    elif isinstance(anchor, AtCenter):
        top = base.top + (base.height - h) // 2
        left = base.left + (base.width - w) // 2
    elif isinstance(anchor, AtPosition) and at is not None:
        row, left = at
        room = {Side.BELOW: screen.top + screen.height - (row + 1), Side.ABOVE: row - screen.top}
        other = Side.ABOVE if anchor.side is Side.BELOW else Side.BELOW
        # The asked side if it fits, else the roomier one (moved in below if neither fits).
        side = anchor.side if room[anchor.side] >= min(h, room[other]) else other
        top = row + 1 if side is Side.BELOW else row - h
    elif isinstance(anchor, Beside):
        top = anchor_area.top + anchor.row
        right = anchor_area.left + anchor_area.width
        room_right, room_left = screen.left + screen.width - right, anchor_area.left - screen.left
        left = right if room_right >= min(w, room_left) else anchor_area.left - w
    else:
        return None
    # Keep it on screen: a float that would hang off an edge moves in.
    top = max(min(top, screen.top + screen.height - h), screen.top)
    left = max(min(left, screen.left + screen.width - w), screen.left)
    area = Rect(top, left, max(w, 0), max(h, 0))
    return _box(view, area, is_float=True)


def _position_cell(view: ViewImpl, anchor: AtPosition, text_area: Rect) -> tuple[int, int] | None:
    """The screen cell of ``anchor.position`` in the anchor View's
    ``text_area``, or None while it's scrolled out of it."""
    target = view.core.clients.view(anchor.view)
    if target is None or target.embed is not None:
        return None
    text = target.buffer.text
    pos = text.clamp(anchor.position)
    gutter = clamp_gutter(target.gutter_width, text_area.width)
    lay = layouter(target, max(text_area.width - gutter, 1))
    rows = walk(target, target.core.decorations.blocks(target), text_area.height, lay)
    i = next((i for i, r in enumerate(rows) if r.line == pos.line and r.block is None), None)
    if i is None:
        return None
    x = display_col(text.line(pos.line), pos.col, tab_width(target), joins_emoji(target)) - target.left_col
    if not 0 <= x < max(text_area.width - gutter, 1):
        return None
    return text_area.top + i, text_area.left + gutter + x


def _extent(size: int | float | None, base: int, screen: int) -> int | None:
    """A fixed float size in cells (``view.Extent``), clamped to the screen."""
    if size is None:
        return None
    cells = size if isinstance(size, int) else max(round(size * base), 1)
    return max(min(cells, screen), 0)


