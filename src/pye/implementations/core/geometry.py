"""Rectangles and rows for one Client (ui/view.py, ui/client.py).

``compute(client)`` lays out the screen; it reads state but changes
nothing, so ``View.height`` and ``View.width`` can use it before any Frame
exists.

- The screen is the Client's size (at most ``MAX_COLS`` by ``MAX_ROWS``)
  minus one Echo Area row.
- A View in the tree has a mode line as its last row. Side-by-side
  children of a SPLIT_H Container are separated by one-column separators;
  children above one another are separated by their mode lines.
- ``Cells`` sizes come first, then ``Share`` weights; Shares shrink first.
- A TABBED Container has one row of tabs and a STACKED one a title row per
  child, above the focused child, which is the only one shown.
- Header rows are drawn by the core at the top of a View, outside its text
  and Embeds: the owner label of a Floating View, the Pass-through row,
  and a Browser's address row. (A tree View shows its label at the start
  of its mode line instead.)
- Floats are as large as their content (gutter and header rows included)
  up to their maxima and the screen, or as large as allowed with an Embed
  set; an axis with a fixed size (cells, or a fraction of the anchor's
  base) has that size, clamped to the screen. A float is moved in to stay
  on screen. A float anchored ``AtPosition`` is hidden while the position is off
  screen.

A View's gutter is as wide as its GutterMarks want (``View.gutter_width``,
set by the Frame builder, since view decorators run only while a Frame is
built), up to half the View's width (``clamp_gutter``). The Frame builder
collects each View's Decorations before it lays out the Frame, so a
float's size and an ``AtPosition`` anchor use the gutter that Frame draws.

Rows: a View's text area shows, from ``top_line``/``top_row`` down, each
line's text row followed by the rows its EmbedBlocks reserve (``walk``).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pye.implementations.textsafe import TAB, sanitize, units
from pye.interfaces.ui.cells import cell_width
from pye.interfaces import core_settings
from pye.interfaces.text.text import Position
from pye.interfaces.ui.client import MAX_COLS, MAX_ROWS, Rect
from pye.interfaces.ui.embed import Browser
from pye.interfaces.ui.view import AtCenter, AtCorner, AtPosition, Cells, Corner, Mode, Share, ViewId

if TYPE_CHECKING:
    from pye.implementations.core.clients import ClientState
    from pye.implementations.core.decorations import Block
    from pye.implementations.core.layout import _Node
    from pye.implementations.core.view import ViewImpl

LABEL, PASS_THROUGH, BROWSER = "label", "pass-through", "browser"


@dataclass(frozen=True, slots=True)
class ViewBox:
    area: Rect  # the whole View: header rows, text area and mode line
    text: Rect  # the rows that show lines and Embeds, gutter included
    gutter_width: int = 0
    mode_line: bool = False
    headers: tuple[str, ...] = ()  # header rows from the top of ``area``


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
    separators: tuple[Rect, ...]
    echo: Rect


# --- measuring text --------------------------------------------------------------------


def tab_width(view: ViewImpl) -> int:
    return view.core.settings.get(core_settings.TAB_WIDTH, view.scope)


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


# --- rows -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """One row of a View's text area: a line's text (``block`` None), or
    row ``offset`` of one of its EmbedBlocks (header row included).
    """

    line: int
    block: Block | None = None
    offset: int = 0


def reserved(blocks: dict[int, list[Block]], line: int) -> int:
    return sum(b.total for b in blocks.get(line, ()))


def _rows_of(line: int, blocks: dict[int, list[Block]], skip: int) -> Iterator[Row]:
    if skip <= 0:
        yield Row(line)
    else:
        skip -= 1
    for block in blocks.get(line, ()):
        if skip >= block.total:
            skip -= block.total
            continue
        for offset in range(skip, block.total):
            yield Row(line, block, offset)
        skip = 0


def walk(view: ViewImpl, blocks: dict[int, list[Block]], height: int) -> list[Row]:
    """The rows ``view`` shows in a text area ``height`` rows high."""
    out: list[Row] = []
    count = view.buffer.text.line_count
    line, skip = view.top_line, min(view.top_row, reserved(blocks, view.top_line))
    while len(out) < height and line < count:
        for row in _rows_of(line, blocks, skip):
            out.append(row)
            if len(out) >= height:
                break
        line, skip = line + 1, 0
    return out


# --- labels ----------------------------------------------------------------------------


def labels_of(view: ViewImpl) -> tuple[str, ...]:
    """The Owner Labels of the owners that opened ``view``, made its Buffer
    or made its Embed, each once.
    """
    out: list[str] = []
    embed = view.embed
    for owner in (view.opener, view.buffer.owner_, embed.owner_ if embed is not None else None):
        if owner is not None and owner.label is not None and owner.label not in out:
            out.append(owner.label)
    return tuple(out)


def label_text(view: ViewImpl) -> str:
    """The label row or mode-line prefix drawn for ``view`` (empty if none)."""
    labels = labels_of(view)
    return sanitize(" " + " ".join(labels) + " ") if labels else ""


def headers_of(view: ViewImpl, *, is_float: bool) -> tuple[str, ...]:
    out: list[str] = []
    if is_float and labels_of(view):
        out.append(LABEL)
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
    tree = Rect(0, 0, width, max(height - 1, 0))
    g = _Layout()
    layout = client.layout
    g.place(layout.root_node, tree)
    for f in layout.floats():
        box = _float(f, tree, g.views)
        if box is not None:
            g.views[f.id] = box
    echo = Rect(max(height - 1, 0), 0, width, 1 if height > 0 else 0)
    if layout.prompt_view is not None:
        g.views[layout.prompt_view.id] = ViewBox(echo, echo)
    return Geometry(g.views, tuple(g.titles), tuple(g.separators), echo)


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


def _box(view: ViewImpl, area: Rect, *, is_float: bool) -> ViewBox:
    headers = headers_of(view, is_float=is_float)
    mode_line = not is_float and area.height > 0
    top = min(len(headers), area.height)
    bottom = 1 if mode_line else 0
    text_h = max(area.height - top - bottom, 0)
    text = Rect(area.top + top, area.left, area.width, text_h)
    gutter = clamp_gutter(getattr(view, "gutter_width", 0), area.width)
    return ViewBox(area, text, gutter, mode_line, headers[:top])


class _Layout:
    def __init__(self) -> None:
        self.views: dict[ViewId, ViewBox] = {}
        self.titles: list[Title] = []
        self.separators: list[Rect] = []

    def place(self, node: _Node, area: Rect) -> None:
        if node.view is not None:
            self.views[node.view.id] = _box(node.view, area, is_float=False)
            return
        if node.mode in (Mode.TABBED, Mode.STACKED):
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
        k = len(node.children)
        if horizontal:
            seps = min(k - 1, max(area.width - k, 0)) if k > 1 else 0
            lengths = _split(area.width - seps, list(node.sizes))
        else:
            seps = 0
            lengths = _split(area.height, list(node.sizes))
        offset = 0
        for i, (child, n) in enumerate(zip(node.children, lengths)):
            if horizontal:
                self.place(child, Rect(area.top, area.left + offset, n, area.height))
                offset += n
                if i < seps:
                    self.separators.append(Rect(area.top, area.left + offset, 1, area.height))
                    offset += 1
            else:
                self.place(child, Rect(area.top + offset, area.left, area.width, n))
                offset += n


def _float(view: ViewImpl, screen: Rect, views: dict[ViewId, ViewBox]) -> ViewBox | None:
    anchor = view.anchor
    base = screen  # what a fraction, a corner or the centre refers to
    if isinstance(anchor, (AtCorner, AtCenter)) and anchor.view is not None:
        anchor_box = views.get(anchor.view)
        if anchor_box is None:
            return None
        base = anchor_box.text
    fixed_w = _extent(view.fixed_width, base.width, screen.width)
    fixed_h = _extent(view.fixed_height, base.height, screen.height)
    max_w = fixed_w if fixed_w is not None else min(view.max_width or screen.width, screen.width)
    max_h = fixed_h if fixed_h is not None else min(view.max_height or screen.height, screen.height)
    headers = headers_of(view, is_float=True)
    gutter = getattr(view, "gutter_width", 0)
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
                w = min(max(widest + gutter, 1), max_w)
            if fixed_h is None:
                blocks = view.core.decorations.blocks(view)
                rows = text.line_count + sum(b.total for bs in blocks.values() for b in bs)
                h = min(rows + len(headers), max_h)
    if isinstance(anchor, AtCorner):
        top = base.top if anchor.corner in (Corner.TOP_LEFT, Corner.TOP_RIGHT) else base.top + base.height - h
        left = base.left if anchor.corner in (Corner.TOP_LEFT, Corner.BOTTOM_LEFT) else base.left + base.width - w
    elif isinstance(anchor, AtCenter):
        top = base.top + (base.height - h) // 2
        left = base.left + (base.width - w) // 2
    elif isinstance(anchor, AtPosition):
        box = views.get(anchor.view)
        target = view.core.clients.view(anchor.view)
        if box is None or target is None:
            return None
        found = position_cell(target, box, anchor.pos)
        if found is None:
            return None
        row, col = found
        top = row + 1
        if top + h > screen.top + screen.height:
            top = row - h
        left = min(col, screen.left + screen.width - w)
    else:
        return None
    # Keep it on screen: a float that would hang off an edge moves in.
    top = max(min(top, screen.top + screen.height - h), screen.top)
    left = max(min(left, screen.left + screen.width - w), screen.left)
    area = Rect(top, left, max(w, 0), max(h, 0))
    return _box(view, area, is_float=True)


def _extent(size: int | float | None, base: int, screen: int) -> int | None:
    """A fixed float size in cells (``view.Extent``), clamped to the screen."""
    if size is None:
        return None
    cells = size if isinstance(size, int) else max(round(size * base), 1)
    return max(min(cells, screen), 0)


def position_cell(view: ViewImpl, box: ViewBox, pos: Position) -> tuple[int, int] | None:
    """The screen cell where ``pos`` is drawn in ``view``, or None when it
    is off screen. Virtual Text isn't counted.
    """
    blocks = view.core.decorations.blocks(view)
    for i, r in enumerate(walk(view, blocks, box.text.height)):
        if r.block is None and r.line == pos.line:
            text = view.buffer.text
            line = text.line(pos.line) if pos.line < text.line_count else ""
            col = display_col(line, pos.col, tab_width(view), joins_emoji(view)) - view.left_col
            if not 0 <= col < max(box.text.width - box.gutter_width, 1):
                return None
            return box.text.top + i, box.text.left + box.gutter_width + col
    return None
