"""Decoration Layers: styling and annotations owned by plugins and kept
separate from the text (CONTEXT.md).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.notification import NotificationId
from kelpye.interfaces.ui.style import Face, StyledRun
from kelpye.interfaces.ui.view import View


@dataclass(frozen=True, slots=True)
class Span:
    """Styles the text in ``range`` with ``face``. Dropped when its range
    collapses because the text was deleted.
    """

    range: Range
    face: Face


class Placement(StrEnum):
    INLINE = "inline"  # drawn at ``at``, pushing the rest of the line right
    END_OF_LINE = "end-of-line"  # drawn after the last character of ``at.line``


@dataclass(frozen=True, slots=True)
class VirtualText:
    """Text that is drawn but isn't in the Buffer, e.g. an inline diagnostic
    or a type hint. It can't be selected, searched or saved, and cursors
    skip over it. Dropped when a deletion spans ``at``.

    ``cursor_line_only``: drawn only in Views whose primary cursor is on
    ``at``'s line.
    """

    at: Position
    runs: tuple[StyledRun, ...]
    placement: Placement = Placement.INLINE
    cursor_line_only: bool = False


@dataclass(frozen=True, slots=True)
class GutterMark:
    """Text drawn in the gutter beside ``line``, e.g. a line number or a
    change marker. Dropped when the line is deleted.

    Each layer or decorator with marks gets its own gutter column, as wide
    as its widest visible mark, so marks from different owners never push
    each other sideways. Higher priority is further right.
    """

    line: int
    run: StyledRun


@dataclass(frozen=True, slots=True)
class EmbedBlock:
    """Reserves ``rows`` rows below ``line`` and draws an Embed in them,
    e.g. a plot under the code that made it. Dropped when the line is
    deleted.

    The block is as wide as the View's text area, or ``cols`` Cells if
    given, and scrolls with the text. Cursors skip over it. A line's blocks
    are stacked in priority order, highest first.

    For the Embed of an owner with an Owner Label (see ``Registrar.child``)
    the core reserves one more row and draws the label in it. That row stays at the top of whatever part of
    the block is visible, so the label can't be scrolled away from the
    Embed, and the Embed is never drawn in it. The core also marks the
    gutter of every row of the block in the ``owner-label`` face, widening
    the gutter to one Cell if the View has none.

    A Client that can't draw the Embed's kind shows its ``alt`` text in the
    reserved rows. ``DecorationLayer.replace`` raises ValueError if ``rows``
    or ``cols`` is less than 1.
    """

    line: int
    embed: EmbedId
    rows: int
    cols: int | None = None


@dataclass(frozen=True, slots=True)
class OriginLabel:
    """A notification's ``origin`` (``ui/notification.py``), drawn by the
    core at ``at`` like INLINE VirtualText, in the ``owner-label`` face no
    Plugin can draw with. The Plugin chooses where; only the core chooses
    the text, so a notification's own text can never pass for its origin.
    Draws nothing once the notification has left the history. Dropped when
    a deletion spans ``at``.
    """

    at: Position
    notification: NotificationId


type Decoration = Span | VirtualText | GutterMark | EmbedBlock | OriginLabel

type ViewDecorator = Callable[[View, int, int], Iterable[Decoration]]
"""``fn(view, first_line, last_line)`` returns Decorations for the visible
lines only (``last_line`` is inclusive). An EmbedBlock it returns is
ignored: blocks change the layout, so they belong in a layer. The core calls
it while building each Frame and doesn't store the result, so it suits anything computed from
what is on screen: line numbers, the current-line highlight, or syntax
highlighting of a large file. It must be fast and must not block. Register
one with ``Registrar.view_decorator``.
"""


class DecorationLayer(Protocol):
    """A named set of Decorations on one Buffer, owned by one Plugin or
    Extension. It may be limited to one View (``Registrar.decoration_layer``).

    Decorations move with edits like Selections do (``map_position``).
    When layers overlap, the higher ``priority`` wins: its Span face is
    listed last, and its VirtualText is drawn first at a shared position.
    Changing a layer schedules a new Frame.

    A layer stores its Decorations and maps them through every edit, so use
    it for data that must stay attached to text, such as diagnostics or
    search matches. For anything derived from the visible lines, use a
    ``ViewDecorator``.
    """

    @property
    def name(self) -> str: ...

    @property
    def priority(self) -> int: ...

    def replace(
        self, decorations: Iterable[Decoration], *, version: int, within: Range | None = None
    ) -> bool:
        """Remove every Decoration that intersects ``within`` (or all of them,
        if ``within`` is None), then add ``decorations``. A VirtualText
        intersects at ``at``; a GutterMark or EmbedBlock at any position
        on its line.

        Raises ValueError for an EmbedBlock whose Embed belongs to another
        owner or is closed.

        ``version`` is the Buffer version the positions were computed
        against. The core maps them through the edits made since that
        version. If the version is too old to map, nothing changes and
        False is returned.
        """
        ...

    def query(self, within: Range) -> Sequence[Decoration]:
        """Decorations that intersect ``within``, sorted by start position."""
        ...
