"""The ``editing`` Plugin's contract: motion units, text
objects, search and the ``Editing`` Service.

``editing`` binds no keys. Its commands (``text-insert``, ``move``,
``delete``, ``file-open``, ``command-execute``, ...) take explicit, typed
arguments, so agents and every keymap share them. The Service holds the
pure functions behind them, for other Plugins such as ``evil``.

A prompt's input is one line: commands that add a line (``newline-insert``,
``line-open``) refuse in a prompt View, and ``case-change`` refuses on a
secret prompt's masked input. ``prompt-select``, ``prompt-mark-toggle``
and the other ``prompt-*`` commands act on the active prompt; ``ignore``
does nothing, for shadowing keys that don't belong somewhere.

Positions are between characters, as everywhere in kelpye. Motions know
nothing about block cursors, inclusive ranges or registers; those belong to
keymap Plugins.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View

INDENT_UNIT: Setting[str] = Setting(
    "editing.indent_unit", str, "    ", "What one level of indentation inserts and shifts by.", read_at="buffer",
    workspace="always")
"""Also what language formatting is told to indent with (``lang``)."""


class Unit(StrEnum):
    """What ``Editing.move`` moves by. A negative count moves backwards."""

    CHAR = "char"  # across lines
    COLUMN = "column"  # within the line
    WORD_START = "word-start"  # vim w / b; an empty line is a word
    WORD_END = "word-end"  # just after the end of a word (Emacs M-f); backwards: after the previous word
    BIG_WORD_START = "big-word-start"  # WORDs: runs of non-blanks
    BIG_WORD_END = "big-word-end"
    LINE = "line"  # vertical, keeping the goal column in Cells
    LINE_START = "line-start"
    LINE_INDENT = "line-indent"  # the first non-blank
    LINE_END = "line-end"  # count n: the end of the line n - 1 below
    PARAGRAPH = "paragraph"  # to the next (previous) empty line
    SENTENCE = "sentence"
    BUFFER = "buffer"  # count < 0: the start, > 0: the end
    BRACKET = "bracket"  # the bracket matching the first one at or after the position on its line
    FIND_CHAR = "find-char"  # before the count-th ``char`` on the line
    TILL_CHAR = "till-char"  # one short of it


class TextObject(StrEnum):
    WORD = "word"
    BIG_WORD = "big-word"
    SENTENCE = "sentence"
    PARAGRAPH = "paragraph"  # whole lines
    QUOTE = "quote"  # char: the quote character
    BRACKET = "bracket"  # char: the opening bracket ( [ { <
    LINE = "line"
    BUFFER = "buffer"


LINE_KEYS = (
    *(KeyBind(k, "move", {"unit": "char", "count": -1}) for k in ("<left>", "C-b")),
    *(KeyBind(k, "move", {"unit": "char"}) for k in ("<right>", "C-f")),
    KeyBind("M-b", "move", {"unit": "word-start", "count": -1}), KeyBind("M-f", "move", {"unit": "word-end"}),
    *(KeyBind(k, "move", {"unit": "line-start"}) for k in ("<home>", "C-a")),
    *(KeyBind(k, "move", {"unit": "line-end"}) for k in ("<end>", "C-e")),
    KeyBind("DEL", "delete", {"unit": "char", "count": -1}),
    *(KeyBind(k, "delete", {"unit": "char"}) for k in ("<delete>", "C-d")),
    *(KeyBind(k, "delete", {"unit": "word-start", "count": -1}) for k in ("C-w", "M-DEL")),
    KeyBind("M-d", "delete", {"unit": "word-end"}),
    KeyBind("C-k", "delete", {"unit": "line-end"}), KeyBind("C-u", "delete", {"unit": "line-start"}),
    *(KeyBind(k, "undo") for k in ("C-/", "C-_")),
)
"""Readline's keys, for a Plugin's own typing Key State, such as the Python
Console's and the assistant's. ``editing`` itself offers them nowhere."""


class CannotMove(Exception):
    """A motion couldn't move, e.g. at the end of the Buffer. A command that
    lets it escape fails with its short message, which ends a keyboard macro.
    """


class CannotResize(Exception):
    """``view-resize`` found no split to resize the View in. Fails the
    command with its short message, as CannotMove."""


type Case = Literal["smart", "sensitive", "ignore"]
"""Smart: case-insensitive unless the pattern has an upper-case letter."""


@dataclass(frozen=True, slots=True)
class SearchResult:
    range: Range | None
    wrapped: bool = False
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class FindAll:
    ranges: tuple[Range, ...]
    truncated: bool = False
    timed_out: bool = False


@dataclass(frozen=True, slots=True)
class Replacements:
    edits: tuple[TextEdit, ...]
    count: int
    truncated: bool = False
    timed_out: bool = False


class Editing(ABC):
    """The ``editing`` Service. ``move``, ``object`` and ``word_at`` are pure.

    Patterns are Python ``regex`` syntax (the ``regex`` package, VERSION0,
    MULTILINE). Matching runs off the event loop with the timeout
    ``editing.search_timeout`` for the whole operation, so a pathological
    pattern can't stall the core; a pattern longer than
    ``editing.max_pattern`` or that doesn't compile raises ValueError.
    """

    @abstractmethod
    def move(self, text: Text, pos: Position, unit: Unit, count: int = 1, *,
             char: str | None = None, goal: int | None = None, tab: int = 8) -> Position:
        """Where ``count`` ``unit``s from ``pos`` lead. ``goal`` is the Cell
        column LINE moves keep (default: ``pos``'s own). Raises CannotMove
        when it can't move at all, ValueError for a missing ``char``.
        """
        ...

    @abstractmethod
    def object(self, text: Text, pos: Position, obj: TextObject, *, inner: bool, count: int = 1,
               char: str | None = None) -> Range | None:
        """The text object around ``pos``, vim's ``i``/``a`` forms, or None."""
        ...

    @abstractmethod
    def word_at(self, text: Text, pos: Position, *, big: bool = False) -> Range | None:
        """The word at or just after ``pos`` on its line, or None."""
        ...

    @abstractmethod
    def column(self, text: Text, pos: Position, tab: int = 8) -> int:
        """``pos``'s column in Cells, tabs expanded."""
        ...

    @abstractmethod
    async def search(self, text: Text, pattern: str, start: Position, *, backward: bool = False,
                     count: int = 1, wrap: bool = True, case: Case = "smart") -> SearchResult:
        """The ``count``-th match starting after ``start`` (backward: ending
        before it), wrapping around the Buffer when ``wrap`` is set.
        """
        ...

    @abstractmethod
    async def find_all(self, text: Text, pattern: str, *, within: Range | None = None, limit: int = 1000,
                       case: Case = "smart") -> FindAll:
        """Every match, up to ``limit``."""
        ...

    @abstractmethod
    async def replace(self, text: Text, pattern: str, template: str, *, lines: tuple[int, int],
                      every: bool = False, case: Case = "smart", limit: int = 100_000) -> Replacements:
        """Edits replacing matches on ``lines`` (first, last, inclusive), the
        first on each line or ``every`` one, with ``template`` expanded by
        ``Match.expand`` (``\\1``, ``\\g<name>``; no code runs).
        """
        ...

    @abstractmethod
    def move_rows(self, view: View, pos: Position, count: int, *, goal: int | None = None) -> Position:
        """Where ``count`` of ``view``'s text rows down (up if negative)
        from ``pos`` lead, as ``View.line_layout`` breaks lines, stopping at
        the Buffer's first and last rows. ``goal`` is the cell from the
        row's start to land on (default: ``pos``'s own).
        """
        ...

    @abstractmethod
    def keep_visible(self, view: View) -> None:
        """Move each Selection whose head ``view`` doesn't show to a cursor
        on its first or last shown row, at the same cell of the row."""
        ...

    @abstractmethod
    def goals(self, view: View, *, rows: bool = False) -> tuple[int, ...] | None:
        """The goals of ``view``'s Selections, kept from the last vertical
        move while its Selections are still the ones it made: columns, or
        with ``rows`` cells from the row's start (``move_rows``). Goals kept
        for the other kind are None.
        """
        ...

    @abstractmethod
    def keep_goals(self, view: View, goals: Sequence[int], *, rows: bool = False) -> None: ...

