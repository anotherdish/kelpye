"""Building Frames (ui/client.py ``Frame``).

For each showing View, from ``top_line``/``top_row`` down (``geometry.walk``):

- Each line's text, tabs expanded (``ui.tab_width``), unsafe characters
  rendered by ``textsafe.units`` in the ``unsafe`` face, each grapheme
  cluster taking the Cells ``cells.graphemes`` gives it, clipped to
  ``[left_col, left_col + width)`` (a cluster cut by an edge becomes
  spaces), or with ``ui.wrap`` on, one Line per row ``geometry.layout_line``
  breaks it into (a breaking space past the edge is cut off; the cursor
  after it shows in the last column). Face and cursor boundaries inside a
  cluster move to its start, so a cluster is never split between Runs.
- Faces, lowest first: the View's base face (``default`` in the tree, the
  float's own face for a float), Spans from layers and view decorators in
  priority order, ``selection`` on non-empty Selections,
  ``cursor-secondary`` at the head of each non-primary Selection, and
  ``unsafe`` last so nothing can hide it. Wherever it is drawn, ``unsafe``
  never looks like the text around it (``StyleTable.unsafe_style``).
- VirtualText: INLINE before the character at ``at`` (higher priority
  first), END_OF_LINE after the line's last character.
- The gutter: one column per layer or decorator with GutterMarks on the
  lines the View can show, as wide as its widest such mark, higher
  priority further right, each mark on every row of its line; then, while
  wrapping, one column with ``WRAPPED`` on continuation rows. The gutter
  is at most half the View's width.
- EmbedBlock rows below their line, highest priority first. A block from
  an owner with an Owner Label has a label row pinned to the top of its visible part,
  outside the Embed, and its gutter rows are marked in ``owner-label``
  (widening an empty gutter to one cell). A Browser block's header row
  shows its address instead. Where the Client can't draw the Embed, or it
  is over ``embeds.max_web_views``, or the Client reported it gone, its
  ``alt`` text fills the rows.
- Header rows (see ``geometry``) and the mode line (``ui.mode_line``, or
  the Buffer's name, modified and read-only flags and its Buffer Type's label),
  which starts with the Owner Labels of whoever opened the View, made its
  Buffer or made its Embed; the active View's then shows the newest labelled
  Transient Keymap and each running Activity's label.
- View chrome (ui/chrome.py): ``ViewFrame.text`` is ``ViewBox.origin``
  and ``Line.row`` counts from its top. A View gets an ``Outline`` from
  ``ui.view.border``/``ui.view.radius`` in ``view-border-active`` or
  ``view-border`` while its ``ui.view.chrome`` is on; a View with a
  sub-owner (``geometry.owners_of``) always gets one, in
  ``view-border-agent`` (``StyleTable.agent_border_style``).
  ``Frame.backdrop`` is the ``separator`` style; each SPLIT_H gap's
  first column draws ``SEPARATOR`` while ``ui.view.border`` is 0 at GLOBAL.
- The Echo Area: the active prompt, else a notification
  (``Notifications.echo``), each prefixed with its owner's ``[label]`` in
  ``owner-label`` when it has an Owner Label.

A View showing a Terminal Embed draws its screen instead of Buffer text
(``_terminal``): the rows ``TerminalEmbedImpl.show`` already made safe,
clipped to the text area, with the screen's cursor when the View is active.
Its styles come from ``StyleTable.terminal``.

Core rows inside a tree View (labels, the Pass-through row, a Browser's
address, block labels and alt text) are ``Bar``s. Inside a Floating View
they are ``Line``s with ``number`` -1, because Bars are drawn beneath every
float and a lower float could cover a higher float's label.

Plugin code called here (mode lines, view titles, view decorators) runs
as the owner that set or registered it, in a span; a failure is logged and
the core's default is drawn.

The Embed lifecycle (``EmbedOpen``/``EmbedClose`` before the Frame) is
brought up to date first, by ``EmbedRegistry.sync``.
"""

from __future__ import annotations

import dataclasses
import logging
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.decorations import Block, Source
from kelpye.implementations.core.embeds import TerminalEmbedImpl
from kelpye.implementations.core.faces import StyleTable, plain
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.implementations.core.geometry import (
    BROWSER,
    LABEL,
    PASS_THROUGH,
    Geometry,
    LaidLine,
    Row,
    Title,
    ViewBox,
    clamp_gutter,
    compute,
    label_text,
    layouter,
    owners_of,
    walk,
    wrap_of,
)
from kelpye.implementations.core.keyboard import escape_chords
from kelpye.implementations.core.owners import run_as
from kelpye.implementations.textsafe import TAB, sanitize, units
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import ScopePath
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.host import ChangeKind
from kelpye.interfaces.hosts.workspace import WorkspaceReasonKind
from kelpye.interfaces.text.selection import Selection
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.client import (
    Bar,
    Cursor,
    CursorShape,
    EmbedPlacement,
    Font,
    Frame,
    Line,
    Outline,
    PassThrough,
    Rect,
    Run,
    Size,
    ViewFrame,
)
from kelpye.interfaces.ui.chrome import SEPARATOR
from kelpye.interfaces.ui.decoration import GutterMark, OriginLabel, Placement, Span, VirtualText
from kelpye.interfaces.ui.embed import Browser, TermStyle
from kelpye.interfaces.ui.keymap import format_keys
from kelpye.interfaces.ui.notification import Ack, Level
from kelpye.interfaces.ui.style import Face, StyledRun
from kelpye.interfaces.ui.view import ViewId, Wrap

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.layout import _Node
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.frame")

MAX_MARK_CELLS = 32
WRAPPED = "\u21aa"  # ↪ in the wrap gutter column, on each continuation row


# --- clipping ---------------------------------------------------------------------------


class _Clip:
    """Collects safe text cell by cell, keeping cells ``[left, right)`` as merged runs."""

    __slots__ = ("col", "left", "right", "runs")

    def __init__(self, left: int, width: int) -> None:
        self.left, self.right = left, left + max(width, 0)
        self.col = 0
        self.runs: list[list[Any]] = []

    @property
    def full(self) -> bool:
        return self.col >= self.right

    def _emit(self, s: str, style: int) -> None:
        # A Client splits each Run into clusters on its own, so Runs are
        # merged only where no cluster would form across the seam.
        if self.runs and self.runs[-1][1] == style and not _joined(self.runs[-1][0], s):
            self.runs[-1][0] += s
        else:
            self.runs.append([s, style])

    def put(self, s: str, style: int) -> None:
        """Append ``s``, which must already be safe (rendered)."""
        if s.isascii():
            a = self.col
            self.col = b = a + len(s)
            lo, hi = max(a, self.left), min(b, self.right)
            if lo < hi:
                self._emit(s[lo - a : hi - a], style)
            return
        for cluster, w in graphemes(s):
            x = self.col
            if x >= self.left and x + w <= self.right:
                self._emit(cluster, style)
            else:
                visible = min(x + w, self.right) - max(x, self.left)
                if visible > 0:
                    self._emit(" " * visible, style)
            self.col = x + w

    def put_unsafe_aware(self, s: str, style: int, unsafe: int) -> None:
        """Append untrusted ``s``, which isn't Buffer text, rendering unsafe
        characters (a joiner between emoji included) in ``unsafe``.
        """
        if s.isascii() and s.isprintable():
            self.put(s, style)
            return
        for u in units(s, False):
            if u.text == TAB:
                self.put("^I", unsafe)
            else:
                self.put(u.text, unsafe if u.unsafe else style)

    def result(self) -> tuple[Run, ...]:
        return tuple(Run(t, s) for t, s in self.runs)


# --- the builder --------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class _Prepared:
    """One View's rows and Decorations, collected once per Frame over the
    lines it can show, ``[lo, hi]``."""

    height: int  # the text area's height they were collected for
    width: int  # the text width its lines were laid out at
    lo: int
    hi: int
    rows: list[Row]
    lay: Callable[[int], LaidLine]
    wrap: bool
    spans: dict[int, list[tuple[int, int, Face]]]
    inline: dict[int, list[tuple[int, _Inline]]]
    eol: dict[int, list[tuple[StyledRun, ...]]]
    columns: list[tuple[int, dict[int, StyledRun]]]
    gutter: int  # the width its GutterMarks (and the wrap column) want, before ``clamp_gutter``


class FrameBuilder:
    def __init__(self, core: Core) -> None:
        self.core = core

    def build(self, client: ClientState, *, frame_id: int, last_input_seq: int) -> Frame:
        self.core.embeds.sync(client)
        return _Build(self.core, client).frame(frame_id, last_input_seq)


class _Build:
    """The state of building one Frame."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self.table = StyleTable(core)
        self.bars: list[Bar] = []
        self.cursor: Cursor | None = None
        self.cursor_shape: CursorShape | None = None  # a Terminal's own shape for ``cursor``
        self.active = client.layout.active
        self.cursor_view = self.active if self.active.focusable else None  # an unfocusable View draws no cursor
        self._prepared: dict[ViewId, _Prepared] = {}
        self.geometry: Geometry = self._layout()

    def _layout(self) -> Geometry:
        """Lay the screen out with this Frame's gutters.

        A gutter is as wide as its GutterMarks, and inline Virtual Text
        takes cells, both given by view decorators only while a Frame is
        built; a float's size and place depend on them. So each shown View's
        Decorations are collected first, and the screen is laid out again
        when a gutter or inline Virtual Text changed. What was collected
        stays valid (a View whose text width then changes is prepared again
        in ``_view``); laying out again can move floats anchored to a
        resized float, which are then collected in turn.
        """
        layout = self.client.layout
        geometry = compute(self.client)
        for _ in range(len(layout.floats()) + 1):
            changed = False
            for view in [*layout.views(), *layout.floats()]:
                box = geometry.views.get(view.id)
                if box is None or view.id in self._prepared:
                    continue
                inline = view.inline_cells
                prepared = self._prepared[view.id] = self._prepare(view, box)
                if prepared.gutter != view.gutter_width or view.inline_cells != inline:
                    view.gutter_width = prepared.gutter
                    changed = True
            if not changed:
                break
            geometry = compute(self.client)
        return geometry

    def _prepare(self, view: ViewImpl, box: ViewBox) -> _Prepared:
        """Collect ``view``'s Decorations, measure its inline Virtual Text
        into ``view.inline_cells`` and lay its rows out. Every line takes a
        row, so the lines shown are among ``[top_line, top_line + height)``:
        collecting over those first fixes the gutter and the Virtual Text
        before the rows are known.
        """
        height = box.text.height
        if isinstance(view.embed, TerminalEmbedImpl):  # no Buffer text, so nothing to decorate
            return _Prepared(height, box.text.width, view.top_line, view.top_line - 1, [], layouter(view, 1),
                             False, {}, {}, {}, [], 0)
        decorations = self.core.decorations
        mode = wrap_of(view)
        wrap = mode is not Wrap.OFF
        width = max(box.text.width - box.gutter_width, 0)
        laid = view.laid
        if laid is not None and laid != (mode, width) and (laid[0], mode) != (Wrap.OFF, Wrap.OFF):
            view._reveal(view.selections.main.head, max(height, 1), max(width, 1))  # rewrapped: keep the cursor shown
        lo = view.top_line
        hi = min(lo + height, view.buffer.text.line_count) - 1
        sources = decorations.collect(view, lo, hi)
        spans, inline, eol = _by_line(sources, lo, hi, view.selections.main.head.line)
        view.inline_cells = {line: tuple((c, self._vt_cells(runs)) for c, runs in items)
                             for line, items in inline.items()}
        columns = self._gutter_columns(sources, lo, hi)
        gutter = sum(w for w, _ in columns) + int(wrap)  # the wrap column, next to the text
        blocks = decorations.blocks(view)
        if any(b.label is not None for line in range(lo, hi + 1) for b in blocks.get(line, ())):
            gutter = max(gutter, 1)
        width = max(box.text.width - clamp_gutter(gutter, box.text.width), 0)
        view.laid = (mode, width)
        lay = layouter(view, max(width, 1))
        with self.core.tracer.span("frame.layout", owner="core") as span:
            rows = walk(view, blocks, height, lay)
            span.set_core("kelpye.rows", len(rows))
            span.set_core("kelpye.lines", len({r.line for r in rows}))
        return _Prepared(height, width, lo, hi, rows, lay, wrap, spans, inline, eol, columns, gutter)

    # --- the Frame ------------------------------------------------------------------

    def frame(self, frame_id: int, last_input_seq: int) -> Frame:
        layout = self.client.layout
        views = [self._view(v, self.geometry.views[v.id], tree=True)
                 for v in layout.views() if v.id in self.geometry.views]
        self._titles()
        self._separators()
        floats = [self._view(v, self.geometry.views[v.id], tree=False)
                  for v in layout.floats() if v.id in self.geometry.views]
        echo = self._echo()
        settings = self.core.settings
        font = Font(settings.get(core_settings.FONT_FAMILY), settings.get(core_settings.FONT_SIZE))
        initial_size = Size(*settings.get(core_settings.INITIAL_SIZE))
        if self.cursor is not None:
            shape = self._shape(self.active)
            self.cursor = Cursor(self.cursor.row, self.cursor.col, self.cursor_shape
                                 or (CursorShape.BLOCK if shape == "block-within" else CursorShape(shape)))
        return Frame(
            frame_id=frame_id,
            last_input_seq=last_input_seq,
            styles=tuple(self.table.styles),
            views=tuple(views),
            echo=echo,
            active=self.active.id,
            font=font,
            backdrop=self.table.style((), GLOBAL_PATH, "separator"),
            bars=tuple(self.bars),
            floats=tuple(floats),
            cursor=self.cursor,
            pass_through=self._pass_through(),
            initial_size=initial_size,
        )

    def _shape(self, view: ViewImpl) -> str:
        """The cursor shape name for ``view``'s Key State (``ui.cursor_shape_by_state``)."""
        settings = self.core.settings
        state = view.key_state
        by_state = settings.get(core_settings.CURSOR_SHAPE_BY_STATE, view) if state else None
        shape = by_state.get(state.name) if by_state and state else None
        return shape or settings.get(core_settings.CURSOR_SHAPE, view)

    def _pass_through(self) -> PassThrough | None:
        instance = self.client.keyboard.passing_through
        if instance is None:
            return None
        return PassThrough(instance.embed, instance.view, escape_chords(self.core))

    # --- one View ---------------------------------------------------------------------

    def _view(self, view: ViewImpl, box: ViewBox, *, tree: bool) -> ViewFrame:
        path = view.scope
        base_face = "default" if tree else view.face
        base = self.table.style((), path, base_face)
        tab = self.core.settings.get_path(core_settings.TAB_WIDTH, path)
        prepared = self._prepared.get(view.id)
        if (prepared is None or prepared.height != box.text.height
                or prepared.width != max(box.text.width - clamp_gutter(prepared.gutter, box.text.width), 0)):
            prepared = self._prepare(view, box)
            view.gutter_width = prepared.gutter
        rows, columns = prepared.rows, prepared.columns
        gutter_width = clamp_gutter(prepared.gutter, box.text.width)
        box = dataclasses.replace(box, gutter_width=gutter_width)
        text_left = box.text.left + gutter_width
        text_width = max(box.text.width - gutter_width, 0)
        core_rows = _CoreRows(self, box, tree=tree, base=base)
        outline = self._outline(view, base)
        origin = box.origin

        # Header rows
        if box.head is not None:
            for i, kind in enumerate(box.headers):
                core_rows.add(box.head.top + i, *self._header(view, kind, path), header=True)

        if isinstance(view.embed, TerminalEmbedImpl):
            lines = self._terminal(view, view.embed, box, path, base_face)
            lines.extend(core_rows.lines())
            lines.sort(key=lambda line: line.row)
            mode_line = self._mode_line(view, box, path) if box.mode_line else None
            return ViewFrame(view.id, box.area, base, tuple(lines), origin, 0, mode_line, outline=outline)

        # Text rows and blocks
        sels = view.selections
        is_active = view is self.cursor_view
        shown_embed = view.embed is not None and self.core.embeds.shown(self.client, view.embed.id, view.id)
        embeds: list[EmbedPlacement] = []
        if shown_embed and box.text.height > 0 and box.text.width > 0:
            assert view.embed is not None
            embeds.append(EmbedPlacement(view.embed.id, box.text, box.text))
        lines: list[Line] = []
        text = view.buffer.text
        heads = [_drawn_head(sel, text) for sel in sels.selections] if self._shape(view) == "block-within" else None
        main_head = heads[sels.primary] if heads is not None else sels.main.head
        top = box.text.top
        unsafe = self.table.unsafe_style((), path, base_face)
        i = 0
        while i < len(rows):
            r = rows[i]
            n = 1
            while i + n < len(rows) and rows[i + n].line == r.line and rows[i + n].block is r.block:
                n += 1  # a run of rows of one line's text, or of one block
            if r.block is not None:
                self._block(view, r.block, r.offset, n, top + i, text_left, text_width, gutter_width, box,
                            core_rows, embeds, path, base_face)
                i += n
                continue
            laid = prepared.lay(r.line)
            bounds = [laid.cells(r.offset + k, text_width, view.left_col) for k in range(n)]
            head = main_head.col if is_active and main_head.line == r.line else None
            clip = _Clip(bounds[0][0], bounds[-1][1] - bounds[0][0])
            x = self._line(clip, text.line(r.line), tab, path, base_face, unsafe, r.line, sels.selections,
                           sels.primary, prepared.spans.get(r.line, ()), prepared.inline.get(r.line, ()),
                           prepared.eol.get(r.line, ()), head, heads=heads)
            segments = [clip.result()] if n == 1 else _split_runs(clip.result(), bounds[0][0], bounds)
            for k, segment in enumerate(segments):
                gutter = self._gutter(columns, r.line, gutter_width, path, base_face, base,
                                      wrapped=r.offset + k > 0 if prepared.wrap else None)
                lines.append(Line(top + i + k - origin.top, r.line, segment, gutter))
            if x is not None and not shown_embed and self.client.keyboard.passing_through is None:
                k = bisect_right(laid.lefts, x) - 1 - r.offset
                col = x - bounds[k][0] if 0 <= k < n else -1
                if laid.wraps and col >= 0:  # past a hanging space: the last column
                    col = min(col, max(text_width, 1) - 1)
                if 0 <= col < max(text_width, 1):
                    self.cursor = Cursor(top + i + k, text_left + col)
            i += n

        lines.extend(core_rows.lines())
        lines.sort(key=lambda line: line.row)
        mode_line = self._mode_line(view, box, path) if box.mode_line else None
        return ViewFrame(view.id, box.area, base, tuple(lines), origin, gutter_width, mode_line, tuple(embeds),
                         outline)

    def _outline(self, view: ViewImpl, base: int) -> Outline | None:
        """``view``'s Outline (ui/chrome.py), the agent floor first."""
        settings = self.core.settings
        path = view.scope
        border = settings.get_path(core_settings.VIEW_BORDER, path)
        chrome = settings.get_path(core_settings.VIEW_CHROME, path)
        radius = settings.get_path(core_settings.VIEW_RADIUS, path) if chrome else 0
        if owners_of(view):
            return Outline(max(border, 1), radius, self.table.agent_border_style(self.table.styles[base].bg))
        if not chrome or border <= 0:
            return None
        face = "view-border-active" if view is self.active else "view-border"
        return Outline(border, radius, self.table.style((face,), path))

    # --- a Terminal ------------------------------------------------------------------------

    def _terminal(self, view: ViewImpl, term: TerminalEmbedImpl, box: ViewBox, path: ScopePath,
                  base_face: Face) -> list[Line]:
        """``term``'s screen as ``view``'s lines: clipped to the text area,
        and narrower or shorter screens leave the rest to the base face.
        """
        screen = term.screen
        if screen is None:
            return []
        width, height = box.text.width, box.text.height
        top = box.text.top - box.origin.top
        styles = term.styles
        plain = TermStyle()
        memo: dict[TermStyle, int] = {}

        def index(style: TermStyle) -> int:
            i = memo.get(style)
            if i is None:
                i = memo[style] = self.table.terminal(style if style in styles else plain, path, base_face)
            return i

        lines: list[Line] = []
        fits = screen.cols <= width
        with self.core.tracer.span("frame.terminal", owner="core") as span:
            for r, line in enumerate(term.lines[:height]):
                if fits:  # each span's Cells are already exact: no clipping
                    runs: list[list[Any]] = []
                    for text, style in line.spans:
                        i = index(style)
                        if runs and runs[-1][1] == i and not _joined(runs[-1][0], text):
                            runs[-1][0] += text
                        else:
                            runs.append([text, i])
                    lines.append(Line(top + r, -1, tuple(Run(t, i) for t, i in runs)))
                    continue
                clip = _Clip(0, width)
                for text, style in line.spans:
                    if clip.full:
                        break
                    clip.put(text, index(style))
                lines.append(Line(top + r, -1, clip.result()))
            span.set_core("kelpye.rows", len(lines))
            span.set_core("kelpye.styles", len(memo))
        cursor = screen.cursor
        if view is self.cursor_view and cursor is not None and cursor[0] < height and cursor[1] < width:
            self.cursor = Cursor(box.text.top + cursor[0], box.text.left + cursor[1])
            self.cursor_shape = screen.cursor_shape
        return lines

    # --- a line of text ------------------------------------------------------------------

    def _line(
        self,
        clip: _Clip,
        s: str,
        tab: int,
        path: ScopePath,
        base_face: Face,
        unsafe: int,
        number: int,
        selections: Sequence[Selection],
        primary: int,
        spans: Sequence[tuple[int, int, Face]],
        inline: Sequence[tuple[int, _Inline]],
        eol: Sequence[tuple[StyledRun, ...]],
        head: int | None,
        join_emoji: bool = True,
        heads: Sequence[Position] | None = None,
    ) -> int | None:
        """Render line ``number`` (text ``s``) into ``clip``; returns the
        display column of ``head``, or None if it wasn't reached.
        ``join_emoji`` is False for text that isn't Buffer text (a prompt's
        input), where a joiner is shown visibly. ``heads`` are where to draw
        each Selection's cursor, when not at its head (``block-within``).
        """
        n = len(s)
        plain = s.isascii() and s.isprintable()
        drawn = () if plain else units(s, join_emoji)
        at: dict[int, int] = {}
        if plain:
            def snap(c: int) -> int:
                return c
        else:
            starts = [u.start for u in drawn]
            at = {u.start: k for k, u in enumerate(drawn)}

            def snap(c: int) -> int:
                """A cut inside a Unit moves to its start."""
                if c >= n:
                    return c
                return starts[bisect_right(starts, c) - 1] if c > 0 else c
        selected: list[tuple[int, int]] = []
        secondary: set[int] = set()
        for k, sel in enumerate(selections):
            start, end = (sel.anchor, sel.head) if sel.anchor <= sel.head else (sel.head, sel.anchor)
            if start != end and start.line <= number <= end.line:
                a = start.col if start.line == number else 0
                b = end.col if end.line == number else n
                if a < b:
                    selected.append((a, b))
            drawn_head = heads[k] if heads is not None else sel.head
            if k != primary and drawn_head.line == number:
                secondary.add(snap(min(drawn_head.col, n)))
        cuts = {0, n}
        for a, b, _ in spans:
            cuts.update((a, b))
        for a, b in selected:
            cuts.update((a, b))
        for c in secondary:
            cuts.update((c, c + 1 if plain else drawn[at[c]].end if c < n else c + 1))
        for c, _ in inline:
            cuts.add(c)
        if head is not None:
            head = snap(min(head, n))
            cuts.add(head)
        cuts = sorted({snap(c) for c in cuts if 0 <= c <= n})
        vt_at: dict[int, list[_Inline]] = {}
        for c, runs in inline:
            vt_at.setdefault(snap(min(c, n)), []).append(runs)
        found: int | None = None

        for a, b in zip(cuts, cuts[1:] + [n + 1]):
            for runs in vt_at.get(a, ()):
                self._virtual(clip, runs, path, base_face)
            if a == head:
                found = clip.col
            if a == n:
                if a in secondary:
                    clip.put(" ", self.table.style(("cursor-secondary",), path, base_face))
                break
            if clip.full:
                return found
            faces = [f for x, y, f in spans if x <= a < y]
            if any(x <= a < y for x, y in selected):
                faces.append("selection")
            if a in secondary:
                faces.append("cursor-secondary")
            stack = tuple(faces)
            style = self.table.style(stack, path, base_face)
            if plain:
                clip.put(s[a:b], style)
                continue
            bad: int | None = None
            k = at[a]
            while k < len(drawn) and drawn[k].start < b:
                u = drawn[k]
                k += 1
                if u.text == TAB:
                    clip.put(" " * (tab - clip.col % tab), style)
                elif u.unsafe:
                    if bad is None:
                        bad = self.table.unsafe_style(stack, path, base_face) if stack else unsafe
                    clip.put(u.text, bad)
                else:
                    clip.put(u.text, style)
        for runs in eol:
            if clip.full:
                break
            self._virtual(clip, runs, path, base_face)
        return found

    def _vt_pieces(self, runs: _Inline) -> Iterator[tuple[str, tuple[Face, ...] | None]]:
        """Virtual Text's untrusted texts and their faces; None for the
        safe text of an OriginLabel, drawn in the Owner Label style."""
        if isinstance(runs, OriginLabel):
            n = self.core.notifications.get(runs.notification)
            if n is not None:
                yield f" {sanitize(n.origin)} ", None
            return
        for run in runs:
            yield run.text, plain(run.faces)

    def _virtual(self, clip: _Clip, runs: _Inline, path: ScopePath, base_face: Face) -> None:
        for text, faces in self._vt_pieces(runs):
            if faces is None:
                clip.put(text, self.table.label_style())
            else:
                clip.put_unsafe_aware(text, self.table.style(faces, path, base_face),
                                      self.table.unsafe_style(faces, path, base_face))

    def _vt_cells(self, runs: _Inline) -> int:
        """The cells ``_virtual`` draws ``runs`` in."""
        clip = _Clip(0, 0)
        for text, faces in self._vt_pieces(runs):
            if faces is None:
                clip.put(text, 0)
            else:
                clip.put_unsafe_aware(text, 0, 0)
        return clip.col

    # --- the gutter --------------------------------------------------------------------------

    def _gutter_columns(self, sources: list[Source], first: int, last: int) -> list[tuple[int, dict[int, StyledRun]]]:
        columns: list[tuple[int, dict[int, StyledRun]]] = []
        for source in sources:
            marks = {d.line: d.run for d in source.decorations
                     if isinstance(d, GutterMark) and first <= d.line <= last}
            if marks:
                width = max(min(cell_width(sanitize(r.text)), MAX_MARK_CELLS) for r in marks.values())
                if width > 0:
                    columns.append((width, marks))
        return columns

    def _gutter(self, columns: list[tuple[int, dict[int, StyledRun]]], line: int, width: int, path: ScopePath,
                base_face: Face, base: int, *, wrapped: bool | None = None) -> tuple[Run, ...]:
        """One row's gutter: each column's mark for ``line`` (on every row
        of it), then, while wrapping, ``WRAPPED`` on a continuation row."""
        if width <= 0:
            return ()
        clip = _Clip(0, width)
        for col_width, marks in columns:
            run = marks.get(line)
            start = clip.col
            if run is not None:
                faces = plain(run.faces)
                inner = _Clip(0, col_width)
                inner.put_unsafe_aware(run.text, self.table.style(faces, path, base_face),
                                       self.table.unsafe_style(faces, path, base_face))
                for t, st in inner.runs:
                    clip.put(t, st)
            clip.put(" " * (start + col_width - clip.col), base)
        if wrapped is not None:
            clip.put(WRAPPED if wrapped else " ", self.table.style(("muted",), path, base_face) if wrapped else base)
        if clip.col < width:
            clip.put(" " * (width - clip.col), base)
        return clip.result()

    # --- EmbedBlocks -----------------------------------------------------------------------------

    def _block(self, view: ViewImpl, block: Block, offset: int, n: int, screen_top: int, text_left: int,
               text_width: int, gutter_width: int, box: ViewBox, core_rows: _CoreRows,
               embeds: list[EmbedPlacement], path: ScopePath, base_face: Face) -> None:
        embed = block.embed
        header = 1 if block.header else 0
        if header:
            core_rows.add(screen_top, *self._block_header(view, block, path))
        if block.label is not None and gutter_width > 0:
            core_rows.gutter(screen_top, n, gutter_width, self.table.label_style())
        # Embed rows visible below the (pinned) header row, block-relative
        clip_start = offset + header
        clip_end = offset + n
        if clip_end <= clip_start:
            return
        first_row = screen_top + (clip_start - offset)
        width = min(block.cols, text_width) if block.cols is not None else text_width
        if self.core.embeds.shown(self.client, embed.id, view.id):
            if width > 0:
                area = Rect(screen_top - offset + header, text_left, block.cols or text_width, block.rows)
                embeds.append(EmbedPlacement(embed.id, area, Rect(first_row, text_left, width, clip_end - clip_start)))
            return
        # the text alternative, from the top of the Embed's rows
        alt = embed.alt.split("\n")
        base = self.table.style((), path, base_face)
        for k in range(clip_end - clip_start):
            index = clip_start + k - header
            if index < len(alt):
                core_rows.add(first_row + k, (Run(_fit(alt[index], width), base),), base, text=True)

    def _block_header(self, view: ViewImpl, block: Block, path: ScopePath) -> tuple[tuple[Run, ...], int]:
        if block.label is not None:
            style = self.table.label_style()
            return (Run(f" {block.label} ", style),), style
        return self._address(block.embed, view, path)

    # --- header rows, mode line, titles ----------------------------------------------------------

    def _header(self, view: ViewImpl, kind: str, path: ScopePath) -> tuple[tuple[Run, ...], int]:
        if kind == LABEL:
            style = self.table.label_style()
            return (Run(label_text(view), style),), style
        if kind == PASS_THROUGH:
            style = self.table.style((), path, "mode-line")
            keys = ", ".join(format_keys((c,)) for c in escape_chords(self.core))
            return (Run(f" {keys}: back to the editor. Keys are going to the embedded content. ", style),), style
        assert kind == BROWSER and view.embed is not None
        return self._address(view.embed, view, path)

    def _address(self, embed: Any, view: ViewImpl, path: ScopePath) -> tuple[tuple[Run, ...], int]:
        style = self.table.style((), path, "mode-line")
        state = self.core.embeds.browser_state(embed.id, view.id)
        if state is None:
            assert isinstance(embed.content, Browser)
            url, secure = embed.content.url, False
        else:
            url, secure = state.url, state.secure
        mark = "secure" if secure else "NOT SECURE"
        mark_style = style if secure else self.table.unsafe_style((), path, "mode-line")
        runs = [Run(f" {mark} ", mark_style)]
        waiting = self.core.browser_asks.waiting(embed.id, view.id)
        if waiting:  # before the address, so a long one can't push it out of sight
            noun = "request" if waiting == 1 else "requests"
            runs.append(Run(f" {waiting} {noun} waiting ", self.table.unsafe_style((), path, "mode-line")))
        runs.append(Run(f" {sanitize(url)} ", style))
        return tuple(runs), style

    def _mode_line(self, view: ViewImpl, box: ViewBox, path: ScopePath) -> tuple[Run, ...]:
        face = "mode-line" if view is self.active else "mode-line-inactive"
        clip = _Clip(0, box.area.width)
        clip.put(label_text(view), self.table.label_style())
        if view is self.active:
            self._transient_indicator(clip, path, face)
            self._activity_indicator(clip, path, face)
        runs = self._call(core_settings.MODE_LINE, view, "frame.mode-line") or _default_mode_line(view)
        self._styled(clip, runs, path, face)
        return clip.result()

    def _transient_indicator(self, clip: _Clip, path: ScopePath, face: Face) -> None:
        """The newest labelled Transient Keymap, drawn by the core ahead of
        any mode line, with its owner's Owner Label, so a modal layer is
        never invisible.
        """
        for t in reversed(self.client.keyboard.transients):
            if t.label is None:
                continue
            if t.owner_label is not None:
                clip.put(sanitize(f" {t.owner_label} "), self.table.label_style())
            clip.put(sanitize(f" [{t.label}] "), self.table.style((), path, face))
            return

    def _activity_indicator(self, clip: _Clip, path: ScopePath, face: Face) -> None:
        """Each running Activity's label, newest first, after the Owner Label
        of whoever began its newest run, so a long-lived layer of keys is
        never invisible."""
        shown: set[str] = set()
        for run in self.core.activities.running():
            if run.activity.name in shown:
                continue
            shown.add(run.activity.name)
            if run.actor_label is not None:
                clip.put(sanitize(f" {run.actor_label} "), self.table.label_style())
            clip.put(sanitize(f" [{run.activity.label}] "), self.table.style((), path, face))

    def _styled(self, clip: _Clip, runs: Sequence[StyledRun], path: ScopePath, base_face: Face) -> None:
        for run in runs:
            faces = plain(run.faces)
            clip.put_unsafe_aware(run.text, self.table.style(faces, path, base_face),
                                  self.table.unsafe_style(faces, path, base_face))

    def _call(self, setting: Setting[Any], view: ViewImpl, span: str) -> tuple[StyledRun, ...] | None:
        """Call a code-only Setting's function for ``view`` as its setter."""
        fn = self.core.settings.get(setting, view)
        if fn is None:
            return None
        owner = self.core.settings.setter(setting, view)
        try:
            with run_as(owner), self.core.tracer.span(span, owner=owner.name if owner else "core"):
                runs = tuple(fn(view))
            if not all(isinstance(r, StyledRun) for r in runs):
                raise TypeError(f"{setting.name} must return StyledRuns")
            return runs
        except Exception:  # noqa: BLE001 - a failing function falls back to the core's default
            log.warning("%s for %s failed", setting.name, view.id, exc_info=True)
            return None

    def _titles(self) -> None:
        for title in self.geometry.titles:
            self._title(title)

    def _title(self, title: Title) -> None:
        node = title.node
        tab = self.table.style((), GLOBAL_PATH, "tab")
        if title.index is None:
            clip = _Clip(0, title.area.width)
            for i, child in enumerate(node.children):
                self._title_runs(clip, _leaf(child), "tab-active" if i == node.focused else "tab")
            self.bars.append(Bar(title.area, tab, clip.result()))
            return
        face = "tab-active" if title.index == node.focused else "tab"
        clip = _Clip(0, title.area.width)
        self._title_runs(clip, _leaf(node.children[title.index]), face)
        self.bars.append(Bar(title.area, self.table.style((), GLOBAL_PATH, face), clip.result()))

    def _title_runs(self, clip: _Clip, view: ViewImpl, face: Face) -> None:
        clip.put(label_text(view), self.table.label_style())
        runs = self._call(core_settings.VIEW_TITLE, view, "frame.view-title") or (StyledRun(view.buffer.name),)
        self._styled(clip, (StyledRun(" "), *runs, StyledRun(" ")), view.scope, face)

    def _separators(self) -> None:
        """``SEPARATOR`` down each SPLIT_H gap's first column, while no
        Outline is set for every View (``ui.view.border`` 0 at GLOBAL)."""
        if self.core.settings.get(core_settings.VIEW_BORDER) > 0:
            return
        style = self.table.style((), GLOBAL_PATH, "separator")
        for gap in self.geometry.gaps:
            if not gap.columns:
                continue
            rect = gap.area
            for r in range(rect.height):
                self.bars.append(Bar(Rect(rect.top + r, rect.left, 1, 1), style, (Run(SEPARATOR, style),)))

    # --- the Echo Area ---------------------------------------------------------------------------------

    def _echo(self) -> ViewFrame:
        client = self.client
        view = client.layout.prompt_view
        assert view is not None
        area = self.geometry.echo
        path = view.scope
        base = self.table.style((), path, "default")
        if area.height == 0:
            return ViewFrame(view.id, area, base, (), area)
        prompt = client.prompt.active
        if prompt is None:
            clip = _Clip(0, area.width)
            shown = self.core.notifications.echo(client.id)
            if shown is not None:
                # The core strips owner-label from every body, so only the origin drawn here has it.
                if shown.label is not None or shown.ack is not Ack.TRANSIENT:
                    clip.put(f"[{sanitize(shown.origin)}] ", self.table.label_style())
                if shown.ack is not Ack.TRANSIENT:
                    level = () if shown.level is Level.INFO else (shown.level.value,)
                    clip.put(f"{shown.level.value}: ", self.table.style(level, path, "default"))
                for run in shown.body:
                    if clip.full:
                        break
                    faces = plain(run.faces)
                    clip.put_unsafe_aware(run.text, self.table.style(faces, path, "default"),
                                          self.table.unsafe_style(faces, path, "default"))
            return ViewFrame(view.id, area, base, (Line(0, 0, clip.result()),), area)
        label = sanitize(prompt.label)
        owner = f"[{sanitize(prompt.owner_label)}] " if prompt.owner_label is not None else ""
        answering = client.prompt.answering_label
        if answering is not None:
            owner += f"for {sanitize(answering)}: "
        label_width = min(cell_width(owner) + cell_width(label), area.width)
        clip = _Clip(0, label_width)
        clip.put(owner, self.table.label_style())
        clip.put(label, base)
        runs = list(clip.result())
        tab = self.core.settings.get_path(core_settings.TAB_WIDTH, path)
        sels = view.selections
        is_active = view is self.cursor_view
        head = sels.main.head.col if is_active and sels.main.head.line == 0 else None
        width = area.width - label_width
        input_clip = _Clip(view.left_col, width)
        unsafe = self.table.unsafe_style((), path, "default")
        x = self._line(input_clip, view.buffer.text.line(0), tab, path, "default", unsafe, 0, sels.selections,
                       sels.primary, (), (), (), head, join_emoji=False)
        runs.extend(input_clip.result())
        if x is not None and 0 <= x - view.left_col < max(width, 1):
            self.cursor = Cursor(area.top, area.left + label_width + x - view.left_col)
        return ViewFrame(view.id, area, base, (Line(0, 0, tuple(runs)),), area)


class _CoreRows:
    """Rows the core draws inside a View: Bars in the tree, Lines numbered
    -1 in a float (see the module docstring).
    """

    def __init__(self, build: _Build, box: ViewBox, *, tree: bool, base: int) -> None:
        self.build = build
        self.box = box
        self.tree = tree
        self.base = base
        self._rows: dict[int, tuple[bool, tuple[Run, ...] | None, tuple[Run, ...]]] = {}  # row: (full, gutter, runs)

    def add(self, row: int, runs: tuple[Run, ...], style: int, *, text: bool = False, header: bool = False) -> None:
        """A row at screen row ``row``: a header row (``ViewBox.head``), the
        text area's whole width, or only right of the gutter when ``text``.
        """
        box = self.box
        gutter = box.gutter_width
        if header and box.head is not None:
            left, width = box.head.left, box.head.width
        else:
            left = box.text.left + (gutter if text else 0)
            width = max(box.text.width - (left - box.text.left), 0)
        clip = _Clip(0, width)
        for run in runs:
            clip.put(run.text, run.style)
        if self.tree:
            self.build.bars.append(Bar(Rect(row, left, width, 1), style, clip.result()))
            return
        if clip.col < width:
            clip.put(" " * (width - clip.col), style)
        if text:
            self._rows[row] = (False, self._rows.get(row, (False, None, ()))[1], clip.result())
        else:
            head, rest = _split_runs(clip.result(), 0, [(0, gutter), (gutter, width)])
            self._rows[row] = (True, head if gutter else None, rest)

    def gutter(self, row: int, n: int, width: int, style: int) -> None:
        """Mark the gutter of ``n`` rows from ``row`` in ``style``."""
        if self.tree:
            self.build.bars.append(Bar(Rect(row, self.box.text.left, width, n), style))
            return
        for r in range(row, row + n):
            full, _, runs = self._rows.get(r, (False, None, ()))
            if not full:
                self._rows[r] = (False, (Run(" " * width, style),), runs)

    def lines(self) -> list[Line]:
        out = []
        gutter = self.box.gutter_width
        for row, (_, g, runs) in self._rows.items():
            if g is None and gutter:
                g = (Run(" " * gutter, self.base),)
            out.append(Line(row - self.box.origin.top, -1, runs, g or ()))
        return out


def _split_runs(runs: tuple[Run, ...], base: int, bounds: Sequence[tuple[int, int]]) -> list[tuple[Run, ...]]:
    """``runs``, drawn from cell ``base``, cut into the cells ``[a, b)`` of
    each of ``bounds`` (in order, not overlapping); cells between them are
    dropped and a cluster cut by an edge becomes spaces."""
    clips = [_Clip(a, b - a) for a, b in bounds]
    k, x = 0, base
    for run in runs:
        end = x + cell_width(run.text)
        while k < len(clips) and clips[k].right <= x:
            k += 1
        j = k
        while j < len(clips) and clips[j].left < end:
            clips[j].col = x
            clips[j].put(run.text, run.style)
            j += 1
        x = end
    return [clip.result() for clip in clips]


# --- helpers ------------------------------------------------------------------------------------------


type _Inline = tuple[StyledRun, ...] | OriginLabel
"""INLINE Virtual Text's runs, or an OriginLabel the core draws itself."""


def _by_line(sources: list[Source], first: int, last: int, cursor_line: int) -> tuple[
    dict[int, list[tuple[int, int, Face]]],
    dict[int, list[tuple[int, _Inline]]],
    dict[int, list[tuple[StyledRun, ...]]],
]:
    """Spans as per-line column ranges (lowest priority first), INLINE
    Virtual Text per line (highest priority first at a shared column) and
    END_OF_LINE Virtual Text per line (highest priority first). Virtual
    Text ``cursor_line_only`` is kept only on ``cursor_line``.
    """
    spans: dict[int, list[tuple[int, int, Face]]] = {}
    inline: dict[int, list[tuple[int, _Inline]]] = {}
    eol: dict[int, list[tuple[StyledRun, ...]]] = {}
    for source in sources:
        for d in source.decorations:
            if isinstance(d, Span):
                if d.face == "owner-label" or d.range.empty:
                    continue
                for line in range(max(d.range.start.line, first), min(d.range.end.line, last) + 1):
                    a = d.range.start.col if line == d.range.start.line else 0
                    b = d.range.end.col if line == d.range.end.line else 1 << 30
                    spans.setdefault(line, []).append((a, b, d.face))
    for source in reversed(sources):
        for d in source.decorations:
            if isinstance(d, VirtualText) and first <= d.at.line <= last:
                if d.cursor_line_only and d.at.line != cursor_line:
                    continue
                if d.placement is Placement.END_OF_LINE:
                    eol.setdefault(d.at.line, []).append(d.runs)
                else:
                    inline.setdefault(d.at.line, []).append((d.at.col, d.runs))
            elif isinstance(d, OriginLabel) and first <= d.at.line <= last:
                inline.setdefault(d.at.line, []).append((d.at.col, d))
    for items in inline.values():
        items.sort(key=lambda item: item[0])  # stable: priority order kept within a column
    return spans, inline, eol


def _joined(a: str, b: str) -> bool:
    """Whether a grapheme cluster would span the seam if ``b`` followed ``a``."""
    if a[-1].isascii() and b[0].isascii():
        return False
    tail = a[-8:]
    seam = 0
    for text, _ in graphemes(tail + b[:8]):
        seam += len(text)
        if seam >= len(tail):
            return seam > len(tail)
    return False


def _fit(s: str, width: int) -> str:
    clip = _Clip(0, width)
    clip.put(sanitize(s), 0)
    return "".join(t for t, _ in clip.runs)


def _leaf(node: _Node) -> ViewImpl:
    while node.view is None:
        node = node.children[node.focused]
    return node.view


def _disk_flag(buffer: Any) -> str:
    """What the default mode line says about a file that changed on disk."""
    if buffer.disk_changed is ChangeKind.DELETED or (buffer.disk_stat is None and buffer.disk_text is not None):
        return " [deleted on disk]"
    return " [changed on disk]" if buffer.disk_changed is not None else ""


def _workspace_flag(view: ViewImpl) -> str:
    """The Buffer's effective Workspace by name, ``~`` marking an adopted
    one, and the Client's Current one (``ClientContext.workspace``, as a
    user's ``ui.mode_line`` reads it through ``client_for(view)``) in ``‹›``
    when it differs: ``  [lib ‹app›]``; just ``  [app]`` when they match."""
    binding = view.buffer.workspace_binding
    current = view.client.context.workspace
    parts: list[str] = []
    if binding is not None:
        adopted = "~" if binding.kind is WorkspaceReasonKind.ADOPTED else ""
        parts.append(adopted + (binding.workspace.root.path.name or "/"))
    if current is not None and (binding is None or binding.workspace != current):
        parts.append(f"‹{current.root.path.name or '/'}›")
    return f"  [{' '.join(parts)}]" if parts else ""


def _default_mode_line(view: ViewImpl) -> tuple[StyledRun, ...]:
    buffer = view.buffer
    flags = (" *" if buffer.modified else "") + (" [read-only]" if buffer.read_only else "") + _disk_flag(buffer)
    state = f" <{view.key_state.name}>" if view.key_state else ""
    if view.zoomed:
        state += " [Z]"
    return (StyledRun(f"{state} {buffer.name}{flags}  ({buffer.type.label}){_workspace_flag(view)} "),)


def _drawn_head(sel: Selection, text: Any) -> Position:
    """Where ``block-within`` draws a Selection's cursor: on the character
    just inside a non-empty Selection at its head, so a block sits on the
    last selected character. A head at a line's start draws on the end of
    the line before, where its line break is.
    """
    head = sel.head
    if sel.anchor >= head:
        return head
    if head.col > 0:
        return Position(head.line, head.col - 1)
    return Position(head.line - 1, len(text.line(head.line - 1)))
