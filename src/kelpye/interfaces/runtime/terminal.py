"""Live terminals (``PluginApi.terminals``): programs running on a pseudo-terminal
of a Host, each behind a ``TERMINAL`` Buffer.

The core owns them, so they outlive the Plugin that started them: across a
Reload, a rolled-back one and one that drops that Plugin, the program, its
screen, its Buffer and the Views showing it stay. A terminal ends when its
program exits, its Buffer closes, its Agent Session ends or the core does.

A Plugin decides what to run (``Launch``) and everything the user touches:
keys, copy mode, links, and what programs may do with the clipboard
(``TerminalClipboard``). Everything a program sends is untrusted.

A View of a terminal draws its live screen, except while the user browses it (in
a type of ``INPUT`` other than ``LIVE_INPUT``), when it shows the Buffer's
text: the screen and scrollback as of ``LiveTerminal.take_snapshot``.
"""

from __future__ import annotations

import itertools
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.text.buffer_type import TERMINAL, BufferType
from kelpye.interfaces.ui.client import MouseKind
from kelpye.interfaces.ui.embed import TermScreen
from kelpye.interfaces.ui.keymap import Key, Mod

if TYPE_CHECKING:
    from kelpye.interfaces.hosts.host import Foreground
    from kelpye.interfaces.runtime.agent_sessions import SessionId
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.text.text import Range

MAX_HISTORY = 1000
"""CommandRecords kept per terminal."""
MAX_SCROLLBACK_BYTES = 16 * 1024 * 1024
"""Scrollback kept per terminal, however many lines it was started with."""
MAX_TITLE = 256
"""Characters kept of a title a program sets."""
MAX_CLIPBOARD_BYTES = 1024 * 1024
"""OSC 52 text, either way."""

_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})


def display(text: str, limit: int = MAX_TITLE, *, keep: str = "") -> str:
    """A program's ``text`` safe to show: control, format (bidi overrides
    included) and separator characters dropped, except those in ``keep``,
    then cut to ``limit`` characters."""
    shown = (c for c in text if c in keep or unicodedata.category(c) not in _HIDDEN)
    return "".join(itertools.islice(shown, limit))  # stops early: a huge title costs only ``limit``


@dataclass(frozen=True, slots=True)
class Launch:
    """A program to run. ``env`` is added to the Host's environment and may
    hold secrets, so ``repr`` leaves it out. ``integrated``: it is a shell
    that reports its prompts and commands (OSC 133)."""

    argv: tuple[str, ...]
    cwd: Location
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    scrollback_lines: int = 10_000
    integrated: bool = False


class TerminalState(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    ENDED = "ended"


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


class TerminalReader(Protocol):
    """A terminal's state now, and what input means in it."""

    def text(self, *, scrollback: bool) -> str:
        """The screen, after the kept scrollback if ``scrollback``, as text:
        exactly a line per row, each without trailing spaces.
        """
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
        """``text`` as pasted: newlines as ``\\r``, and every end marker
        (``ESC[201~``) removed until none is left, then in bracketed-paste
        markers when the program asked for them.
        """
        ...

    def encode_mouse(self, kind: MouseKind, button: int, row: int, col: int, mods: Mod) -> bytes | None:
        """What the program asked to be sent for this mouse input, or None
        when its ``modes.mouse`` doesn't cover it.
        """
        ...


@dataclass(frozen=True, slots=True)
class CommandRecord:
    """One command a shell reported running.

    ``exit_code`` is None while it runs. ``output_lines`` is the
    [first, last) range of its output in the terminal's scrollback, or None
    once that has scrolled away. ``command`` and ``cwd`` are what the shell
    reported: untrusted.
    """

    id: int
    terminal: str
    host: str
    cwd: str | None
    command: str
    started_ms: int  # Unix time
    duration_ms: int | None
    exit_code: int | None
    output_lines: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What the Buffer's text was last copied from. ``screen``'s rows are its
    last lines, from line ``top`` on: ``lines`` is their text, and ``wrapped``
    says which ran past the edge."""

    top: int
    screen: TermScreen
    lines: tuple[str, ...]
    wrapped: tuple[bool, ...]


@dataclass(frozen=True, slots=True)
class RunResult:
    """One command typed at a shell's prompt (``LiveTerminal.run``).
    ``exit_code`` is None on a timeout, when the command keeps running.
    ``output`` is plain text, untrusted, with ``cut`` characters gone from its
    front. ``cwd`` is where the shell said it ran."""

    exit_code: int | None
    timed_out: bool
    output: str
    cut: int
    duration_ms: int
    cwd: str | None


class LiveTerminal(Protocol):
    """One terminal. ``agents`` are the Owner Labels of every Agent Session
    that ever started or sent it input: what they ran may still be running."""

    @property
    def buffer(self) -> Buffer: ...
    @property
    def start(self) -> Location:
        """Where its program was last started, which no program can change."""
        ...
    @property
    def root(self) -> Location | None:
        """The root it is the default terminal of, wherever its shell goes."""
        ...
    @property
    def session(self) -> SessionId | None:
        """The live Agent Session it ends with."""
        ...
    @property
    def started_by(self) -> str | None:
        """The Owner Label of the Agent Session that started it; None: the user."""
        ...
    @property
    def agents(self) -> frozenset[str]: ...
    @property
    def integrated(self) -> bool: ...
    @property
    def state(self) -> TerminalState: ...
    @property
    def exit_code(self) -> int | None: ...
    @property
    def used(self) -> bool:
        """Whether its current program was sent input (``send``, ``run``); automatic
        replies to the program don't count, and a restart starts over."""
        ...
    @property
    def title(self) -> str:
        """The program's, made safe to show."""
        ...
    @property
    def cwd(self) -> str | None:
        """The directory the program last reported (OSC 7)."""
        ...
    @property
    def cwd_host(self) -> str:
        """The machine it named with it, lower-case; empty for none."""
        ...
    @property
    def elsewhere(self) -> bool:
        """Whether that is another machine (a program over ssh, say): its
        paths aren't on this Host."""
        ...
    @property
    def host_names(self) -> frozenset[str]:
        """The names this Host goes by in OSC 7 and file:// URLs."""
        ...
    @property
    def home(self) -> PurePosixPath | None: ...
    @property
    def size(self) -> tuple[int, int]:
        """Columns and rows."""
        ...
    @property
    def records(self) -> Sequence[CommandRecord]:
        """Commands the shell reported, oldest first."""
        ...
    @property
    def reader(self) -> TerminalReader | None:
        """None until its first program starts."""
        ...
    @property
    def snapshot(self) -> Snapshot | None: ...

    def screen(self) -> TermScreen | None:
        """Draw the screen now if it changed, and return it."""
        ...

    def take_snapshot(self) -> Snapshot | None:
        """Copy the scrollback and screen into the Buffer's text."""
        ...

    def output_range(self, command: int) -> Range | None:
        """Where the output of the ``CommandRecord`` with this id is in the
        Buffer's text, or the command's own line when it wrote nothing.
        None while the text doesn't hold it. Raises KeyError for no such record."""
        ...

    def send(self, data: bytes) -> None:
        """Queue input for the program; dropped once it has exited. An Agent
        Session acting now joins ``agents``. Raises ValueError when too much is
        waiting for a program that isn't reading."""
        ...

    async def drained(self, timeout: float = 1.0) -> None:
        """Wait, at most ``timeout`` seconds, until queued input is written."""
        ...

    async def foreground(self) -> Foreground:
        """What holds the terminal: not busy once ended, ``busy`` None when
        the Host can't tell."""
        ...

    async def run(self, command: str, *, timeout: float, prompt_timeout: float, output_max: int) -> RunResult:
        """Type ``command`` at the shell's prompt and wait for it to finish,
        keeping the last ``output_max`` characters it writes. Raises
        ValueError if the shell has exited, isn't ``integrated``, runs a
        command already, or shows no prompt within ``prompt_timeout``."""
        ...

    async def restart(self, launch: Launch) -> None:
        """Start a program in an ended terminal, on the same Host. An Agent Session
        acting now joins ``agents``; cancelling the caller doesn't cancel the start."""
        ...

    async def kill(self) -> None:
        """End the program, or stop one still starting; the Buffer stays."""
        ...


class LiveTerminals(Protocol):
    def all(self) -> Sequence[LiveTerminal]:
        """Every one whose Buffer is open, oldest first."""
        ...

    def get(self, buffer: Buffer) -> LiveTerminal | None: ...

    async def start(self, launch: Launch, *, name: str, type: BufferType = TERMINAL,
                    size: tuple[int, int] | None = None, root: Location | None = None,
                    session: SessionId | None = None) -> LiveTerminal:
        """Run ``launch`` in a new Buffer of ``type``, a kind of ``TERMINAL``.
        Cancelling the caller doesn't cancel the start; a failed one leaves no Buffer."""
        ...


class TerminalClipboard(ABC):
    """A Service at ``TERMINAL``: what programs may do with the user's
    clipboard (OSC 52). Without one, they are refused."""

    @abstractmethod
    async def write(self, terminal: LiveTerminal, text: str) -> None:
        """The program asked to set the clipboard."""

    @abstractmethod
    async def read(self, terminal: LiveTerminal) -> str | None:
        """What to answer a program asking for the clipboard; None refuses."""


__all__ = [
    "MAX_CLIPBOARD_BYTES", "MAX_HISTORY", "MAX_SCROLLBACK_BYTES", "MAX_TITLE", "CommandRecord", "Launch",
    "LiveTerminal", "LiveTerminals", "Modes", "MouseMode", "RunResult", "Snapshot", "TerminalClipboard",
    "TerminalReader", "TerminalState", "display",
]
