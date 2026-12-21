"""Views and the Layout, a tiling tree of Containers plus Floating Views (CONTEXT.md).

Four Settings, read at each View's Scope path, shape how a View behaves
(``core_settings``); the prompt View ignores them:

- ``ui.show_mode_line``: see ``core_settings.SHOW_MODE_LINE``.
- ``ui.focusable``: False makes a View that is never focused while a
  focusable View exists. ``Layout.focus`` raises for it, ``open``,
  ``split`` and ``float`` with ``focus`` leave focus where it is,
  ``neighbor`` skips it, and if the active View becomes unfocusable (its
  Setting or its Buffer changes) the most recently active focusable View
  becomes active before the next Frame, publishing ``ViewFocused``. It draws no cursor. A
  mouse-1 press focuses a focusable View but leaves focus where it is for
  this one; mouse keys over it still resolve at it (``KeyResolver.resolve``).
- ``ui.wrap``: see ``core_settings.WRAP``.
- ``ui.dedicated``: True makes a View that keeps its Buffer (``show``
  raises ``ViewDedicated``) and closes when that Buffer closes
  (``Buffers.close``), unless it is the last focusable View in its tree.

Prefer a View's own Scope (``api.at(view)``) for ``ui.focusable`` and
``ui.dedicated``, e.g. for a tab bar: set at a Buffer Type, they lock every
View that comes to show a Buffer of that type.
"""

from __future__ import annotations

import builtins
import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, NewType, Protocol

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.config.scope import Provenance, ScopePath
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.style import Face

if TYPE_CHECKING:
    from kelpye.interfaces.ui.embed import Embed
    from kelpye.interfaces.ui.keymap import KeyState

ViewId = NewType("ViewId", str)

type Placement = Literal["other", "replace", "tab", "right", "below", "left", "above"]
"""Where ``Layout.place`` shows a Buffer, relative to a View."""
PLACEMENTS: tuple[Placement, ...] = ("other", "replace", "tab", "right", "below", "left", "above")


class Wrap(StrEnum):
    """How a View breaks a line longer than its width into rows (``ui.wrap``)."""

    OFF = "off"  # one row per line, scrolled horizontally
    WORD = "word"  # after a space; a longer word breaks between grapheme clusters
    CHAR = "char"  # between any two grapheme clusters


class LineLayout(Protocol):
    """One Buffer line as its View draws it, in cells, inline Virtual Text
    included. Columns are code points; ``x`` counts cells from a row's start.
    """

    @property
    def rows(self) -> int:
        """Text rows the line takes: 1 unless it wraps."""
        ...

    def span(self, row: int) -> tuple[int, int]:
        """The ``[start, end)`` columns ``row`` draws. A space a row breaks
        at belongs to the row it ends."""
        ...

    def x_of(self, col: int) -> tuple[int, int]:
        """The row and ``x`` at which ``col`` is drawn, after any inline
        Virtual Text at ``col``."""
        ...

    def col_at(self, row: int, x: int) -> int:
        """The column drawn at ``x`` of ``row``, clamped to the row: past
        its end, the row's last column, or the line's end on the last row.
        A cell of inline Virtual Text gives the column after it."""
        ...


class ViewDedicated(ValueError):
    """``View.show`` refused another Buffer for a dedicated View
    (``ui.dedicated``). ``provenance`` is where its ``ui.dedicated`` value
    came from, so the message names who made it dedicated.
    """

    def __init__(self, view: ViewId, provenance: Provenance) -> None:
        super().__init__(f"View {view} is dedicated to its Buffer (ui.dedicated set by {provenance.source})")
        self.view = view
        self.provenance = provenance


class View(Protocol):
    """A View belongs to exactly one Client's Layout for its whole life.
    Changing anything here schedules a new Frame.
    """

    @property
    def id(self) -> ViewId: ...

    @property
    def buffer(self) -> Buffer: ...

    @property
    def scope(self) -> ScopePath:
        """``(view,) + buffer.scope``, with each running Activity's Scope
        (newest started first) before GLOBAL (``runtime/activity.py``)."""
        ...

    @property
    def prompt(self) -> bool:
        """True for a Client's prompt View, which lives for as long as the
        Client does. Its Buffer's type is ``PROMPT``.
        """
        ...

    @property
    def selections(self) -> SelectionSet:
        """Always valid in ``buffer.text``. Edits to the Buffer move the Selections automatically."""
        ...

    def select(self, selections: SelectionSet) -> None:
        """Clamp the Selections into the text, store them, and publish
        ``SelectionChanged`` if they changed.
        """
        ...

    @property
    def top_line(self) -> int:
        """The first visible line."""
        ...

    @property
    def top_row(self) -> int:
        """How many rows of ``top_line`` are scrolled out above the View:
        first the line's text rows (one unless it wraps), then the rows its
        ``EmbedBlock`` Decorations reserve.
        """
        ...

    @property
    def height(self) -> int:
        """The number of visible rows, as laid out by the core. Rows
        reserved by ``EmbedBlock`` Decorations count, so fewer text lines
        than this may be showing.
        """
        ...

    @property
    def left_col(self) -> int:
        """The first visible column, in cells; 0 while ``ui.wrap`` is on."""
        ...

    @property
    def width(self) -> int:
        """The number of visible text columns, excluding the gutter."""
        ...

    @property
    def wraps(self) -> bool:
        """True while ``ui.wrap`` breaks long lines into rows (never in the prompt View)."""
        ...

    def scroll_to(self, line: int, left_col: int | None = None, *, row: int = 0) -> None:
        """Clamp ``line`` into the Buffer and make it the top line, with
        ``row`` (clamped to the line's rows) as ``top_row``. If ``left_col``
        is given and the View doesn't wrap, scroll horizontally to it too.
        """
        ...

    def scroll_rows(self, rows: int) -> int:
        """Scroll down ``rows`` rows (up if negative), counting text and
        ``EmbedBlock`` rows, clamped to the Buffer's first and last rows.
        Returns the rows actually scrolled, signed."""
        ...

    def line_layout(self, line: int) -> LineLayout:
        """How ``line`` is drawn at this View's width and ``ui.wrap``."""
        ...

    def visible_rows(self) -> tuple[Range, ...]:
        """Each text row shown, top to bottom, as the Buffer range it draws
        (``LineLayout.span``). ``EmbedBlock`` rows are left out."""
        ...

    def reveal(self, pos: Position) -> None:
        """Scroll as little as possible to show ``pos``'s row; and, unless
        the View wraps, its column."""
        ...

    def show(self, buffer: Buffer) -> None:
        """Show a different Buffer in this View. Selections go back to where
        this View last left that Buffer, or to the start. Removes the
        View's Embed. Publishes ``ViewSwitched``, except for the prompt
        View. Showing the Buffer already shown does nothing.

        Raises ValueError for a closed Buffer, and ``ViewDedicated`` for
        another Buffer when the View is dedicated (``ui.dedicated``).
        """
        ...

    @property
    def embed(self) -> Embed | None:
        """The Embed drawn over this View's text area, if any."""
        ...

    def set_embed(self, embed: Embed | None) -> None:
        """Draw ``embed`` over the whole text area, or remove it with None.

        The View still shows its Buffer, which is the Embed's text form:
        a Client that can't draw the Embed's kind shows the Buffer, and so
        do agents and tests. Selections and scrolling still apply to it.
        The mode line and title row stay visible.

        The Embed is removed when its owner goes away. Raises ValueError for
        the prompt View.
        """
        ...

    @property
    def key_state(self) -> KeyState | None:
        """The View's Key State. Keymaps bound for it are checked before
        stateless ones at each Scope (``KeyResolver.resolve``).

        The core sets it to ``keys.initial_state`` at the View's Scope path
        when the View is created, shows another Buffer, or its Buffer's
        type changes. The prompt View is the exception: it takes it when a
        prompt opens and has None between prompts. Plugins change it from
        there (evil's ``ESC``).
        """
        ...

    def set_key_state(self, state: KeyState | None) -> None:
        """Set the Key State; TypeError for anything but a ``KeyState`` or
        None. If it changes, publishes ``KeyStateChanged`` and clears this View's Pending
        input, so a command that changes state and pends arguments does it
        in that order. It is runtime, not configuration, so agents may set it.
        """
        ...

    @property
    def zoomed(self) -> bool:
        """True while a Container holding this View is zoomed and hides
        something for it (siblings or tab/title rows). The default mode
        line shows ``[Z]``.
        """
        ...


class Mode(StrEnum):
    """How a Container arranges its children."""

    SPLIT_H = "split-h"  # side by side
    SPLIT_V = "split-v"  # one above the other
    TABBED = "tabbed"  # only the focused child is shown, under one row of tabs
    STACKED = "stacked"  # only the focused child is shown, under one title row per child


class Direction(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    UP = "up"
    DOWN = "down"


class Axis(StrEnum):
    WIDTH = "width"  # along a SPLIT_H Container
    HEIGHT = "height"  # along a SPLIT_V Container


@dataclass(frozen=True, slots=True)
class Cells:
    """A length in Cells along the Container's axis. ValueError if negative."""

    n: int

    def __post_init__(self) -> None:
        if isinstance(self.n, bool) or not isinstance(self.n, int) or self.n < 0:
            raise ValueError(f"Cells must be an int >= 0, not {self.n!r}")


type Basis = Cells


@dataclass(frozen=True, slots=True)
class Flex:
    """A child's size along its Container's axis: CSS ``flex: grow shrink
    basis``, with no minimum size, so any child can shrink to 0.

    Within a Container the Layout keeps the grows of the children with
    grow > 0 summing to 1, so each is that child's fraction of the
    flexible space: what is left after the bases and the gaps. Raises
    ValueError for a grow or shrink that is not finite or is negative.
    """

    grow: float = 1.0
    shrink: float = 1.0
    basis: Basis = Cells(0)

    def __post_init__(self) -> None:
        for name in ("grow", "shrink"):
            v = getattr(self, name)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise ValueError(f"Flex.{name} must be a finite number >= 0, not {v!r}")
        if not isinstance(self.basis, Cells):
            raise ValueError(f"Flex.basis must be Cells, not {self.basis!r}")

    @classmethod
    def fixed(cls, cells: int) -> Flex:
        """Exactly ``cells``, never growing or shrinking while space allows: a bar."""
        return cls(0.0, 0.0, Cells(cells))


@dataclass(frozen=True, slots=True)
class Initial:
    """A size for ``Layout.open``: about ``cells`` along the axis now, kept
    as a ratio after (a ``Flex`` with basis 0). Never stored in the tree.
    ValueError if below 1."""

    cells: int

    def __post_init__(self) -> None:
        if isinstance(self.cells, bool) or not isinstance(self.cells, int) or self.cells < 1:
            raise ValueError(f"Initial.cells must be an int >= 1, not {self.cells!r}")


@dataclass(frozen=True, slots=True)
class Leaf:
    view: ViewId


@dataclass(frozen=True, slots=True)
class Container:
    """Has at least one child. ``flex`` has one entry per child and is
    ignored in TABBED and STACKED modes. ``focused`` is the index of the
    child that was focused last, which is the one shown in those modes.
    A ``zoomed`` Container lays out only its focused child (and dedicated
    leaves); see ``Layout.zoom``.
    """

    mode: Mode
    children: tuple[LayoutNode, ...]
    flex: tuple[Flex, ...]
    focused: int = 0
    zoomed: bool = False


type LayoutNode = Leaf | Container


class Corner(StrEnum):
    TOP_LEFT = "top-left"
    TOP_RIGHT = "top-right"
    BOTTOM_LEFT = "bottom-left"
    BOTTOM_RIGHT = "bottom-right"


@dataclass(frozen=True, slots=True)
class AtCorner:
    """In a corner of ``view``'s text area, or of the whole screen above
    the Echo Area when ``view`` is None.
    """

    corner: Corner
    view: ViewId | None = None


@dataclass(frozen=True, slots=True)
class AtCenter:
    """Centred on ``view``'s text area, or on the whole screen above the
    Echo Area when ``view`` is None.
    """

    view: ViewId | None = None


class Side(StrEnum):
    BELOW = "below"
    ABOVE = "above"


@dataclass(frozen=True, slots=True)
class AtPosition:
    """Next to ``position`` in ``view``'s Buffer, on ``side`` of its line,
    or the other side when there's no room, e.g. a hover or completion menu.

    It follows ``position`` through edits and is hidden while ``position``
    is scrolled out of ``view``. The float closes when ``view`` closes or
    shows another Buffer.
    """

    view: ViewId
    position: Position
    side: Side = Side.BELOW


@dataclass(frozen=True, slots=True)
class Beside:
    """To the right of ``view``'s box, its top ``row`` rows below the box's
    top, or to the left when there's more room there, e.g. documentation
    beside a completion menu.
    """

    view: ViewId
    row: int = 0


type Anchor = AtCorner | AtCenter | AtPosition | Beside

type Extent = int | float
"""A fixed float size: a number of cells (an ``int`` >= 1), or a fraction
in (0, 1] (a ``float``) of the anchor's base, which is the anchored View's
text area for an Anchor with a ``view``, and the screen otherwise. Always clamped to the screen; a fraction is at least one cell.
"""


class Layout(Protocol):
    """One Client's arrangement of Views, modelled on a tiling window
    manager: a tree of Containers whose leaves are Views, plus Floating
    Views drawn over it. Every UI element is a View placed in one of the
    two: a side panel is a child of the root, a set of tabs is a
    TABBED Container, a popup is a float.

    Methods take a View and act on it or on its parent Container, so
    callers never handle Container identities. The prompt View lives in the
    Echo Area and isn't part of the tree or the floats. The tree always
    contains at least one View, and a focusable one (``ui.focusable``)
    unless Settings made every View unfocusable. Exactly one View (in the
    tree, floating or the prompt) is active: a focusable one whenever one
    exists.

    Children of a split are sized by their ``Flex``; a View with
    ``Flex.fixed`` keeps its Cells as the window resizes, and the others
    keep their ratios. A child's grow is set only by ``open``'s ``size``:
    no other method makes it 0 or makes it more than 0. Tab and title rows are drawn by the core from
    ``core_settings.VIEW_TITLE``.
    """

    @property
    def root(self) -> LayoutNode: ...

    @property
    def active(self) -> View: ...

    def views(self) -> Sequence[View]:
        """Views in the tree, depth first, in child order, including those
        hidden behind a tab or by a zoom. Excludes floats.
        """
        ...

    def focus(self, view: View) -> None:
        """Make ``view`` active. Publishes ``ViewFocused``. Raises
        ValueError for a View that isn't focusable (``ui.focusable``)."""
        ...

    def show_buffer(self, buffer: Buffer, *, view: View | None = None) -> View:
        """Go to ``buffer``: focus the most recently focused focusable View
        of this Layout showing it (in the tree, behind a tab, or floating;
        never the prompt), bringing it forward; else show it in ``view``
        (default: the most recently focused tree View) and focus that.
        Returns the focused View. Raises ViewDedicated as ``View.show``.
        """
        ...

    def open(
        self,
        buffer: Buffer,
        *,
        beside: View | None = None,
        side: Direction = Direction.RIGHT,
        size: Flex | Initial | None = None,
        focus: bool = True,
    ) -> View:
        """Open a new View of ``buffer`` in the tree, on ``side`` of ``beside``.

        - If ``beside``'s Container already runs along that axis (SPLIT_H or
          TABBED for LEFT/RIGHT, SPLIT_V or STACKED for UP/DOWN), the new
          View becomes its sibling.
        - Otherwise ``beside`` is wrapped in a new SPLIT_H or SPLIT_V
          Container together with the new View.
        - ``beside=None`` places it at that edge of the whole tree, which is
          how a docked panel is made.

        ``size`` is taken from ``beside`` (the whole tree when None), so
        its siblings keep their sizes: None takes half of its share,
        ``Initial(n)`` up to ``n`` Cells of it (leaving it at least one),
        and a ``Flex`` is stored as given. With ``focus`` the new
        View becomes active, unless it isn't focusable (``ui.focusable``,
        read once it shows ``buffer``). Raises ValueError if ``beside`` is a
        float or isn't in this Layout.
        """
        ...

    def open_tab(self, buffer: Buffer, *, beside: View, focus: bool = True) -> View:
        """Open a new View of ``buffer`` as a tab right after ``beside``.

        - If ``beside``'s Container is TABBED, the new View joins it.
        - Otherwise ``beside`` alone is wrapped, in its place and with its
          size, in a new TABBED Container, with the new View after it; its
          siblings are untouched. Closing either tab collapses the Container
          back (see ``close``).

        With ``focus`` the new View becomes active and its tab shown, unless
        it isn't focusable (``ui.focusable``); otherwise the shown tab and
        the active View don't change. Raises ValueError if ``beside`` is a
        float or isn't in this Layout.
        """
        ...

    def place(self, buffer: Buffer, placement: Placement, *, beside: View) -> View:
        """Show ``buffer`` relative to ``beside`` and focus it. A focusable
        tree View already showing it is focused instead.

        - ``other``: in the most recently focused other focusable,
          undedicated tree View, else a new View right of ``beside``.
        - ``replace``: in ``beside``; as ``other`` when ``beside`` is
          dedicated.
        - ``tab``: ``open_tab``. ``right``, ``below``, ``left``, ``above``:
          ``open`` on that side.

        Returns the View showing it. Raises ValueError if ``beside`` isn't
        in this Layout's tree.
        """
        ...

    def split(self, view: View, side: Direction = Direction.RIGHT, *, focus: bool = True) -> View:
        """``open`` the same Buffer beside ``view``, with a copy of its
        Selections. Raises like ``open``.
        """
        ...

    def set_mode(self, view: View, mode: Mode) -> None:
        """Change how ``view``'s parent Container arranges its children. A
        View that is the whole tree is first wrapped in a Container.
        """
        ...

    def zoom(self, view: View, levels: int | None = None) -> None:
        """Focus ``view``, then zoom its ``levels`` nearest Containers (all
        with None); the tree is unchanged.

        - A zoomed split lays out only the child holding ``view``, filling
          its area, plus dedicated leaves (``ui.dedicated``), such as a tab bar.
        - A zoomed TABBED or STACKED Container drops its tab or title rows.

        Publishes ``ZoomChanged`` when a flag changed. Zoom ends with
        ``unzoom``, when a View it hides is focused or opened (only the
        Containers hiding it clear), or when the View it shows closes.
        Raises ValueError for a View not in the tree, an unfocusable one,
        or ``levels`` less than 1.
        """
        ...

    def unzoom(self, view: View) -> bool:
        """Clear zoom on every Container holding ``view``; returns whether any was zoomed."""
        ...

    def resize(self, view: View, axis: Axis, cells: int) -> None:
        """Grow ``view`` by ``cells`` along ``axis`` (shrink when negative).

        It acts in the nearest Container holding ``view`` that splits along
        ``axis`` (SPLIT_H for WIDTH), isn't zoomed, and where the child
        holding ``view`` and another child have grow > 0. The space comes
        from the next such sibling, else the previous one, and is clamped so
        neither goes below 1 Cell. Children with grow 0 are untouched; the
        Container's flexible children keep ratios after. Raises ValueError
        for a float, or when no Container qualifies.
        """
        ...

    def resize_to(self, view: View, axis: Axis, fraction: builtins.float) -> None:
        """Make the child holding ``view`` ``fraction`` (between 0 and 1,
        exclusive) of the flexible space of the Container ``resize`` would
        act in; its other flexible children keep their ratios to each other.
        Raises like ``resize``, and ValueError for any other fraction.
        """
        ...

    def balance(self) -> None:
        """Give the children with grow > 0 of every split an equal share."""
        ...

    def neighbor(self, view: View, direction: Direction) -> View | None:
        """The View that focus would move to from ``view`` in that
        direction, or None at the edge. In TABBED and STACKED Containers
        this steps through the tabs. Views that aren't focusable
        (``ui.focusable``) are skipped. From a float, in any direction, it
        is the most recently active focusable View in the tree: floats are
        reached by opening them with ``focus``, not by moving. While a
        prompt is active, down from the bottom of the tree is the prompt
        View, and up from it is the most recently active tree View.
        """
        ...

    def move(self, view: View, direction: Direction) -> None:
        """Move ``view`` one step in that direction: past a sibling, or out
        of its Container into the parent when it is at the edge. Containers
        left with one child collapse. Does nothing at the edge of the tree.
        """
        ...

    def float(
        self,
        buffer: Buffer,
        anchor: Anchor,
        *,
        width: Extent | None = None,
        height: Extent | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        face: Face = "float",
        focus: bool = False,
    ) -> View:
        """Float ``buffer`` over the Container tree, and return its Floating View.

        A float is identified by its Buffer: if a float of this Layout
        already shows ``buffer`` (the top-most, if ``View.show`` gave two
        floats the same Buffer), it is moved and resized to these arguments
        and kept in its place in the drawing order. Otherwise a new float
        opens. So callers keep the Buffer, not the View, and call ``float``
        whenever they want it shown. To dismiss it, close the Buffer, or
        ``close`` the View.

        - It is an ordinary View (Selections, Scope, Decoration Layers) with
          no mode line.
        - Each axis is sized one of two ways. A fixed ``width`` / ``height``
          (an ``Extent``) keeps that size whatever the content. Otherwise it
          is as large as its Buffer's content, up to ``max_width`` /
          ``max_height`` (default: the screen), and resizes as the content
          changes. With an Embed set on it, it is as large as allowed.
        - ``face`` is its base face, so its background can differ from the
          text beneath.
        - Later floats are drawn over earlier ones.
        - With ``focus`` it becomes active and receives keys, unless it
          isn't focusable (``ui.focusable``); otherwise the active View
          doesn't change.

        Visibility: an open float is drawn whenever the View it is anchored
        to is. While that View is hidden behind a tab or by a zoom, the
        float is hidden too, and it comes back with it.

        Lifetime: it closes when its Buffer closes, when the View it is
        anchored to closes, when the owner that first floated it goes away
        (see ``Registrar``), or when the Client detaches.

        Raises ValueError for a closed Buffer, a maximum or a cell count
        less than 1, a fraction outside (0, 1], both a size and a maximum
        for one axis, or an anchor naming a View that isn't in this Layout.
        """
        ...

    def floats(self) -> Sequence[View]:
        """Floating Views, bottom-most first."""
        ...

    def recent_tree_view(self) -> View:
        """The most recently active focusable View in the tree (never a float
        or the prompt): where a command run from the prompt acts. Else any
        focusable tree View; else the first, which may be chrome such as a
        tab bar when Settings made every View unfocusable."""
        ...

    def close(self, view: View) -> None:
        """Remove ``view``. In the tree, Containers left with one child collapse.
        If the closed View was active, the most recently active focusable
        View in the tree becomes active.

        Raises ValueError when ``view`` is the prompt View, or when closing
        it would leave the tree without a focusable View.
        """
        ...
