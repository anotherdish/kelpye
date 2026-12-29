"""``TerminalEngine``: a live terminal's VT parser and screen model, private to
the core. An implementation wraps one emulator library, so the library can
change without touching anything else.

The engine only turns bytes into state and keys into bytes. It does no I/O
and no policy: everything a program asks of the terminal beyond drawing
comes back from ``feed`` as an ``EngineEvent`` to allow, refuse or ask about. Everything in an event is untrusted.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from kelpye.interfaces.runtime.terminal import TerminalReader
from kelpye.interfaces.ui.embed import TermRow, TermScreen


@dataclass(frozen=True, slots=True)
class Title:
    text: str


@dataclass(frozen=True, slots=True)
class Bell:
    pass


@dataclass(frozen=True, slots=True)
class ClipboardWrite:
    text: str


@dataclass(frozen=True, slots=True)
class ClipboardRead:
    pass


@dataclass(frozen=True, slots=True)
class Cwd:
    """OSC 7: ``host`` as the program wrote it, empty when it gave none."""

    host: str
    path: str


@dataclass(frozen=True, slots=True)
class Mark:
    """OSC 133 shell integration: A prompt starts, B the command line starts,
    C its output starts, D it finished with ``exit_code`` (None if not
    given). ``line`` counts from the first line ever written, so it stays
    valid as scrollback grows; ``command`` is OSC 633 E's command line, if
    the shell sent one with C.
    """

    kind: Literal["A", "B", "C", "D"]
    line: int
    exit_code: int | None = None
    command: str | None = None


@dataclass(frozen=True, slots=True)
class Reply:
    """Bytes the terminal would answer a query with; ``query`` names
    the query, so only harmless ones are sent.
    """

    query: Literal["device-attributes", "cursor-position", "mode", "colour", "keyboard", "other"]
    data: bytes

# Queries that could echo program-chosen text back as input (title reports,
# DECRQSS, image protocols) are "other", which is never sent.


type EngineEvent = Title | Bell | ClipboardWrite | ClipboardRead | Cwd | Mark | Reply


class TerminalEngine(TerminalReader, Protocol):
    """One terminal's state. Not thread-safe; never blocks."""

    def feed(self, data: bytes) -> Sequence[EngineEvent]:
        """Parse program output, which may end mid-sequence or mid-character
        (the rest comes with the next call). Returns what it asked for, in
        order. Never raises for any input. An OSC string longer than
        ``MAX_CLIPBOARD_BYTES`` is dropped, not reported.
        """
        ...

    def resize(self, cols: int, rows: int) -> None:
        """Raises ValueError outside 1..``hosts.PTY_MAX``. Damages every row."""
        ...

    def screen(self, previous: TermScreen | None = None) -> TermScreen:
        """The screen now, each row exactly ``cols`` cells, with the cursor
        clamped onto the screen (a pending wrap shows at the last column).
        Rows undamaged since ``previous`` was made are the same objects as
        in it; a cursor move damages its old and new rows. Clears the
        damage.
        """
        ...

    @property
    def damaged(self) -> bool:
        """Whether the screen changed since ``screen`` was last called."""
        ...

    def scrollback(self, first: int, last: int) -> Sequence[TermRow]:
        """Lines [first, last) counted as ``Mark.line`` counts, clipped to
        what is still kept (screen included). Raises ValueError if
        ``first`` < 0 or ``first`` > ``last``.
        """
        ...

    @property
    def first_line(self) -> int:
        """The ``Mark.line`` of the first line ``text(scrollback=True)``
        returns: the oldest scrollback line still kept."""
        ...

    @property
    def screen_line(self) -> int:
        """The ``Mark.line`` of the screen's first row."""
        ...


type EngineFactory = Callable[[int, int, int], TerminalEngine]
"""``factory(cols, rows, scrollback_lines)``; the engine also keeps no more
than ``MAX_SCROLLBACK_BYTES`` of scrollback. Raises ValueError as
``resize`` does, or for ``scrollback_lines`` < 0.
"""
