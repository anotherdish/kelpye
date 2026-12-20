"""``TerminalEngine``: the terminal Plugin's VT parser and screen model,
private to the Plugin. An implementation wraps one emulator library, so the
library can change without touching the rest of the Plugin.

The engine only turns bytes into state and keys into bytes. It does no I/O
and no policy: everything a program asks of the terminal beyond drawing
comes back from ``feed`` as an ``EngineEvent`` for the Plugin to allow,
refuse or ask about. Everything in an event is untrusted.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

from kelpye.interfaces.ui.client import MouseKind
from kelpye.interfaces.ui.embed import TermRow, TermScreen
from kelpye.interfaces.ui.keymap import Key, Mod


class MouseMode(StrEnum):
    """What mouse input the program asked for."""

    NONE = "none"
    PRESS = "press"  # presses and releases
    DRAG = "drag"  # and moves with a button held
    ANY = "any"  # and all moves


@dataclass(frozen=True, slots=True)
class Modes:
    app_cursor: bool = False  # cursor keys send ESC O x
    bracketed_paste: bool = False
    alt_screen: bool = False
    mouse: MouseMode = MouseMode.NONE
    focus_events: bool = False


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
    """Bytes the terminal would answer a query with; nothing is sent unless
    the Plugin writes them to the program. ``query`` names the query so the
    Plugin can allow only harmless ones.
    """

    query: Literal["device-attributes", "cursor-position", "mode", "colour", "keyboard", "other"]
    data: bytes

# Queries that could echo program-chosen text back as input (title reports,
# DECRQSS, image protocols) are "other", which the Plugin never sends.


type EngineEvent = Title | Bell | ClipboardWrite | ClipboardRead | Cwd | Mark | Reply


class TerminalEngine(Protocol):
    """One terminal's state. Not thread-safe; never blocks."""

    def feed(self, data: bytes) -> Sequence[EngineEvent]:
        """Parse program output, which may end mid-sequence or mid-character
        (the rest comes with the next call). Returns what it asked for, in
        order. Never raises for any input. An OSC string longer than
        ``terminal.MAX_CLIPBOARD_BYTES`` is dropped, not reported.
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

    def text(self, *, scrollback: bool) -> str:
        """The screen, after the kept scrollback if ``scrollback``, as text:
        exactly a line per row, each without trailing spaces.
        """
        ...

    @property
    def first_line(self) -> int:
        """The ``Mark.line`` of the first line ``text(scrollback=True)``
        returns: the oldest scrollback line still kept."""
        ...

    def link_at(self, row: int, col: int) -> str | None:
        """The OSC 8 hyperlink target at a screen cell. Untrusted."""
        ...

    def wrapped(self, row: int) -> bool:
        """Whether screen row ``row`` was soft-wrapped: its line ran past the
        last column and continues on ``row + 1``. False for a line ended by
        the program (CR LF, a cursor move) and for a row outside the screen.
        A resize leaves no row wrapped that no longer runs past the edge.
        """
        ...

    @property
    def modes(self) -> Modes: ...

    def encode_key(self, key: Key) -> bytes | None:
        """What the key sends in the current modes, or None for a key a
        terminal can't send (e.g. ``s-a``).
        """
        ...

    def encode_text(self, text: str) -> bytes: ...

    def encode_paste(self, text: str) -> bytes:
        """``text`` as pasted: newlines as ``\r``, and every end marker
        (``ESC[201~``) removed until none is left, then in bracketed-paste
        markers when the program asked for them.
        """
        ...

    def encode_mouse(self, kind: MouseKind, button: int, row: int, col: int, mods: Mod) -> bytes | None:
        """What the program asked to be sent for this mouse input, or None
        when its ``modes.mouse`` doesn't cover it.
        """
        ...


type EngineFactory = Callable[[int, int, int], TerminalEngine]
"""``factory(cols, rows, scrollback_lines)``; the engine also keeps no more
than ``terminal.MAX_SCROLLBACK_BYTES`` of scrollback. Raises ValueError as
``resize`` does, or for ``scrollback_lines`` < 0.
"""
