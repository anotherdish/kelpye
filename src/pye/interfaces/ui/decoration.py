"""Decoration Layers: styling and annotations owned by plugins and kept
separate from the text (CONTEXT.md).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from pye.interfaces.text.text import Position, Range
from pye.interfaces.ui.style import Face, StyledRun
from pye.interfaces.ui.view import View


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
    """

    at: Position
    runs: tuple[StyledRun, ...]
    placement: Placement = Placement.INLINE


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


type Decoration = Span | VirtualText | GutterMark

type ViewDecorator = Callable[[View, int, int], Iterable[Decoration]]
"""``fn(view, first_line, last_line)`` returns Decorations for the visible
lines only (``last_line`` is inclusive). The core calls it while building
each Frame and doesn't store the result, so it suits anything computed from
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
        intersects at ``at``; a GutterMark at any position on its line.

        ``version`` is the Buffer version the positions were computed
        against. The core maps them through the edits made since that
        version. If the version is too old to map, nothing changes and
        False is returned.
        """
        ...

    def query(self, within: Range) -> Sequence[Decoration]:
        """Decorations that intersect ``within``, sorted by start position."""
        ...
