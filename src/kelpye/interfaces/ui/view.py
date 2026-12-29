"""Views and the Layout: a tiled main area, docks around it, and Floating Views (CONTEXT.md).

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
  (``Buffers.close``), unless it is the last focusable View in MAIN.
  A View in a dock always closes with its Buffer.

``ui.region``, read at a Buffer, is the Region a new View of it opens in
(``Layout.open``).

Prefer a View's own Scope (``api.in_scope(view)``) for ``ui.focusable`` and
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
from kelpye.interfaces.config.scope import Provenance, ScopePath, ViewScope
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.style import Face

if TYPE_CHECKING:
    from kelpye.interfaces.ui.embed import Embed
    from kelpye.interfaces.ui.view_type import ViewType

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


class Peek(Protocol):
    """A Buffer drawn in a View that doesn't show it (``View.peek``)."""

    @property
    def buffer(self) -> Buffer: ...

    @property
    def closed(self) -> bool: ...

    def close(self) -> None:
        """Draw the View's own Buffer again. Closing twice does nothing."""
        ...


class View(Protocol):
    """A View belongs to exactly one Client's Layout for its whole life.
    Changing anything here schedules a new Frame.
    """

    @property
    def id(self) -> ViewId: ...

    @property
    def buffer(self) -> Buffer: ...

    @property
    def scope(self) -> ViewScope:
        """This View's own Scope: ``view.scope & NORMAL`` is this View in
        normal state."""
        ...

    @property
    def scope_path(self) -> ScopePath:
        """``(view, *buffer.scope_path)``, with each running Activity (newest
        started first, ``runtime/activity.py``), then the lineage of each of
        ``types``, before GLOBAL."""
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
        Returns the rows actually scrolled, signed. While the View peeks,
        this scrolls what is peeked at: a live terminal goes through its
        scrollback and follows its output again at the end."""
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
    def peeking(self) -> Peek | None:
        """What it draws in place of ``buffer``, if anything."""
        ...

    def peek(self, buffer: Buffer, *, at: Position | None = None) -> Peek:
        """Draw ``buffer`` live in this View without showing it, e.g. as a
        preview. This View's ``buffer``, Selections, ``top_line``, View Types
        and Keymaps stay its own, and nothing else learns of it: no Event,
        no Extension, no change to the recently shown order.

        A live terminal is drawn at the size it has, its last rows that
        aren't blank in sight, clipped on the right. With ``at`` the
        Buffer's text is drawn instead, around that position. An Embed over
        a whole View isn't drawn, only the Buffer's text, and a Page between
        lines gives its text alternative.

        It replaces an earlier peek here, and ends with ``Peek.close``, the
        owner that asked, either Buffer, this View, or ``show``. Raises
        ValueError for a closed Buffer, one that may hold a secret (masked,
        or a ``PROMPT``), and for the prompt View.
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
    def types(self) -> tuple[ViewType, ...]:
        """The View Types it is in, one of each family, the most recently
        entered family first (``ui/view_type.py``).

        The core enters ``ui.initial_view_types`` when the View is created,
        shows another Buffer, or its Buffer's type changes; types of
        families that Setting doesn't name stay. The prompt View does so
        when a prompt opens and is in none between prompts. Plugins change
        them from there (evil's ``ESC``).
        """
        ...

    def active(self, type: ViewType) -> ViewType | None:
        """The one of ``types`` that is ``type`` or descends from it:
        ``view.active(EVIL)`` is ``NORMAL`` in normal state."""
        ...

    def enter(self, *types: ViewType) -> None:
        """Be in each of ``types``, in place of the current type of its
        family. A family the View wasn't in goes first in ``types``.

        If anything changes, publishes ``ViewTypesChanged`` and clears this
        View's Pending input, so a command that changes type and pends
        arguments does it in that order. It is runtime, not configuration,
        so agents may do it, except on a View that asks for a secret
        (PermissionError). Raises ValueError for a type that isn't
        registered or two of one family, TypeError for anything else.
        """
        ...

    def leave(self, type: ViewType) -> None:
        """Be in no type of the family if ``active(type)``, else do nothing.
        Otherwise like ``enter``."""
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


class Region(StrEnum):
    """Where a tree View sits: the main area, or a dock around it
    (``ui.region``). The screen is ``LEFT | (MAIN over BOTTOM) | RIGHT``."""

    MAIN = "main"
    LEFT = "left"
    RIGHT = "right"
    BOTTOM = "bottom"


DOCKS = (Region.LEFT, Region.RIGHT, Region.BOTTOM)


@dataclass(frozen=True, slots=True)
class Dock:
    """A dock as ``Layout.docks`` sees it. ``size`` is its ``ui.dock.*.size``
    Setting; the drawn size may be smaller (``Layout``). ``root`` is a
    Container whose leaves are the dock's Views, in order: SPLIT_V for a
    side dock, SPLIT_H for the bottom one."""

    region: Region
    size: Cells
    shown: bool
    root: LayoutNode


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
    manager: tree Views in Regions, plus Floating Views drawn over them.

    - MAIN is a tree of Containers whose leaves are Views, tiled freely;
      a set of tabs is a TABBED Container.
    - LEFT, RIGHT and BOTTOM are docks around it (``Region``), each a flat
      list of Views (``Dock``). A dock exists while it holds a View and
      can be hidden. Its size is ``ui.dock.left.size``, ``.right.size``
      or ``.bottom.size``, drawn no wider than 40% of the screen (MAIN
      keeps at least a third of it) or, for BOTTOM, no taller than 40% of
      MAIN's column.
    - Where a new View goes is ``open``'s ``region``, else ``ui.region``
      read at its Buffer.

    Methods take a View and act on it or its parent Container, so callers
    never handle Container identities; splits, ``move`` and zoom stay in
    the View's Region. The prompt View lives in the Echo Area, in no
    Region. MAIN always holds a focusable View (``ui.focusable``) unless
    Settings made every View unfocusable. Exactly one View (tree, floating
    or the prompt) is active: a focusable one whenever one exists, never
    one in a hidden dock (focusing one shows its dock).

    Children of a split are sized by their ``Flex``; a View with
    ``Flex.fixed`` keeps its Cells as the window resizes, and the others
    keep their ratios. A child's grow is set only by ``open``'s ``size``:
    no other method makes it 0 or makes it more than 0. Tab and title rows are drawn by the core from
    ``core_settings.VIEW_TITLE``.
    """

    @property
    def root(self) -> LayoutNode:
        """MAIN's tree."""
        ...

    @property
    def active(self) -> View: ...

    def views(self) -> Sequence[View]:
        """Tree Views: MAIN's depth first in child order, then each dock's
        (LEFT, RIGHT, BOTTOM), including those hidden behind a tab, a zoom
        or a hidden dock. Excludes floats.
        """
        ...

    def docks(self) -> Sequence[Dock]:
        """The docks that exist, in LEFT, RIGHT, BOTTOM order."""
        ...

    def region_of(self, view: View) -> Region | None:
        """The Region holding ``view``; None for a float or the prompt View."""
        ...

    def recent_view(self, region: Region = Region.MAIN) -> View:
        """The most recently active focusable View in ``region``: where a
        command run from the prompt, a dock or a float acts in MAIN. Else
        any focusable View there; else its first, which may be chrome such
        as a tab bar. ValueError for a dock that doesn't exist."""
        ...

    def focus(self, view: View) -> None:
        """Make ``view`` active, showing its dock if hidden. Publishes
        ``ViewFocused``. Raises ValueError for a View that isn't focusable
        (``ui.focusable``)."""
        ...

    def show_buffer(self, buffer: Buffer, *, view: View | None = None) -> View:
        """Go to ``buffer``: focus the most recently focused focusable View
        of this Layout showing it (in the tree, behind a tab, in a hidden
        dock or floating; never the prompt), bringing it forward. Else a
        Buffer whose ``ui.region`` is a dock opens there, and one in MAIN
        is shown in ``view``, or ``recent_view()`` when ``view`` is None,
        the prompt or in a dock. Returns the focused View. Raises
        ViewDedicated as ``View.show``.
        """
        ...

    def open(
        self,
        buffer: Buffer,
        *,
        region: Region | None = None,
        beside: View | None = None,
        side: Direction = Direction.RIGHT,
        size: Flex | None = None,
        focus: bool = True,
    ) -> View:
        """Open a new View of ``buffer`` in ``region`` (None: ``ui.region``
        read at ``buffer``), showing a hidden dock.

        In MAIN, on ``side`` of ``beside``:

        - If ``beside``'s Container already runs along that axis (SPLIT_H or
          TABBED for LEFT/RIGHT, SPLIT_V or STACKED for UP/DOWN), the new
          View becomes its sibling.
        - Otherwise ``beside`` is wrapped in a new SPLIT_H or SPLIT_V
          Container together with the new View.
        - ``beside=None`` places it at that edge of MAIN's tree; a
          ``beside`` in another Region means ``recent_view()``.

        In a dock it goes after ``beside`` (before it for LEFT or UP) when
        ``beside`` is in that dock, else last.

        ``size`` is taken from ``beside`` (the whole tree when None), so
        its siblings keep their sizes: None takes half of its share, and a
        ``Flex`` is stored as given. In a dock None is an equal share. With
        ``focus`` the new View becomes active, unless it isn't focusable
        (``ui.focusable``, read once it shows ``buffer``). Raises
        ValueError if ``beside`` is a float or isn't in this Layout.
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
        float, in a dock (docks have no tabs) or isn't in this Layout.
        """
        ...

    def place(self, buffer: Buffer, placement: Placement, *, beside: View) -> View:
        """Show ``buffer`` relative to ``beside`` and focus it. A focusable
        tree View already showing it is focused instead; else a Buffer
        whose ``ui.region`` is a dock opens there. For a MAIN Buffer,
        ``beside`` in a dock means ``recent_view()``:

        - ``other``: in the most recently focused other focusable,
          undedicated View in MAIN, else a new View right of ``beside``.
        - ``replace``: in ``beside``; as ``other`` when ``beside`` is
          dedicated.
        - ``tab``: ``open_tab``. ``right``, ``below``, ``left``, ``above``:
          ``open`` on that side.

        Returns the View showing it. Raises ValueError if ``beside`` isn't
        in this Layout's tree.
        """
        ...

    def split(self, view: View, side: Direction = Direction.RIGHT, *, focus: bool = True) -> View:
        """``open`` the same Buffer beside ``view`` in its Region, with a
        copy of its Selections. Raises like ``open``.
        """
        ...

    def set_mode(self, view: View, mode: Mode) -> None:
        """Change how ``view``'s parent Container arranges its children. A
        View that is the whole tree is first wrapped in a Container.
        ValueError for a View in a dock.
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
        """Give the children with grow > 0 of every split in MAIN an equal share."""
        ...

    def neighbor(self, view: View, direction: Direction) -> View | None:
        """The View that focus would move to from ``view`` in that
        direction, or None at the edge. In TABBED and STACKED Containers
        this steps through the tabs. Views that aren't focusable
        (``ui.focusable``) are skipped. At a Region's edge it crosses to the
        Region beyond (MAIN and LEFT or RIGHT side by side, BOTTOM below
        MAIN and between LEFT and RIGHT), skipping hidden docks, landing on
        that Region's ``recent_view``. From a float, in any direction, it
        is the most recently active focusable tree View: floats are
        reached by opening them with ``focus``, not by moving. While a
        prompt is active, down from the bottom of the tree is the prompt
        View, and up from it is the most recently active tree View.
        """
        ...

    def move(self, view: View, direction: Direction) -> None:
        """Move ``view`` one step in that direction: past a sibling, or out
        of its Container into the parent when it is at the edge. Containers
        left with one child collapse. Does nothing at the edge of its
        Region (``move_to_region`` changes Region).
        """
        ...

    def move_to_region(self, view: View, region: Region) -> None:
        """Move ``view`` into ``region``: last in a dock, showing it if
        hidden, or beside ``recent_view()`` in MAIN. Its old dock goes when
        it empties. Does nothing in its own Region. Raises ValueError for a
        float or the prompt, and when MAIN would be left without a
        focusable View."""
        ...

    def set_dock_shown(self, region: Region, shown: bool) -> None:
        """Show or hide the dock at ``region``. Hiding the dock holding the
        active View focuses ``recent_view()``; floats ``AtPosition`` or
        ``Beside`` one of its Views close. Raises ValueError for MAIN or a
        dock that doesn't exist."""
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

    def close(self, view: View) -> None:
        """Remove ``view``. In MAIN, Containers left with one child
        collapse; a dock left with no View goes. If the closed View was
        active, the most recently active focusable tree View in a shown
        Region becomes active.

        Raises ValueError when ``view`` is the prompt View, or when closing
        it would leave MAIN without a focusable View.
        """
        ...
