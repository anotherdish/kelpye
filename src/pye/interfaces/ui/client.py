"""The Client contract, as core-side types (ADR 0001).

``proto/pye/v1/editor.proto`` is the wire form of these types. The two are
converted only at the transport boundary. Clients such as the Textual TUI
are launchers that attach through ``Core``; they aren't Plugins.

Input loop:

- Inputs are handled one at a time, in order. The loop waits for each
  command, except that a command waiting on Prompt or Keyboard lets later
  inputs through to the prompt or capture.
- C-g cancels the running command's task.
- ``Frame.last_input_seq`` means every input up to and including that
  sequence number has been fully handled.
- A ``Mouse`` is turned into a mouse key (see ``keymap.KeyChord``) and
  dispatched like a key, through captures and then the Keymaps of the View
  under the pointer. The core works out what was hit; Clients send only
  screen cells. Drags are latest-wins: if several are waiting, only the
  newest is handled. A Mouse outside the screen is dropped.
- A ``Paste`` runs the command named by ``core_settings.PASTE_COMMAND`` with ``text=``.

Text safety. Text can come from untrusted files, file names and remote
hosts, so every string in every ``ServerOutput`` is made safe once, where it
leaves the core (``Session.output``), for both transports:

- C0 controls, DEL and C1 controls become caret notation such as ``^[``
  (the core has already expanded tabs).
- Lone surrogates become U+FFFD.
- Bidirectional-override and zero-width characters are shown visibly, as
  ``<U+202E>``, so text can't be displayed differently from what it is.

``Clipboard.text`` is the one exception: it is delivered unchanged, capped
at ``MAX_CLIPBOARD_BYTES``, and a Client must hand it to the terminal
encoded (OSC 52 base64), never written raw.

The core keeps every message under ``MAX_MESSAGE_BYTES`` by truncating run
text, so a Client never has to drop a session over an oversized Frame.

The core computes all geometry. Positions and sizes are in terminal cells,
with wide characters taking two, and are absolute screen coordinates unless
stated otherwise.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NewType, Protocol

from pye.interfaces.ui.keymap import Key, Mod
from pye.interfaces.ui.view import ViewId

PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_CLIPBOARD_BYTES = 1024 * 1024

ClientId = NewType("ClientId", str)


# --- client → core -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hello:
    """What the Client's terminal can do. ``colors`` is 16, 256 or
    16777216. ``dark`` is whether the background is dark, or None if the
    Client can't tell.
    """

    protocol_version: int
    client_name: str
    width: int
    height: int
    kitty_keys: bool  # whether the Client can distinguish C-i from tab, etc.
    colors: int = 16
    dark: bool | None = None


@dataclass(frozen=True, slots=True)
class Resize:
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Paste:
    text: str


class MouseKind(StrEnum):
    PRESS = "press"
    RELEASE = "release"
    DRAG = "drag"  # moved to another cell with a button held
    WHEEL_UP = "wheel-up"
    WHEEL_DOWN = "wheel-down"
    WHEEL_LEFT = "wheel-left"
    WHEEL_RIGHT = "wheel-right"


@dataclass(frozen=True, slots=True)
class Mouse:
    """``button`` is 1 (left), 2 (middle) or 3 (right), and 0 for the
    wheel. Clients don't send pointer movement with no button held.
    """

    kind: MouseKind
    row: int
    col: int
    button: int = 0
    mods: Mod = Mod.NONE


type ClientInput = Key | Mouse | Resize | Paste


# --- core → client -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedStyle:
    """A concrete style, with every face already applied. A None colour is
    the terminal's own default. Clients only reduce colours to what their
    terminal supports.
    """

    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    reverse: bool = False


@dataclass(frozen=True, slots=True)
class Run:
    """``text`` drawn with ``Frame.styles[style]``."""

    text: str
    style: int


@dataclass(frozen=True, slots=True)
class Rect:
    top: int
    left: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Line:
    """One visible row. ``runs`` cover only the visible columns; Selections,
    secondary cursors and Virtual Text are already applied. ``gutter`` is
    padded by the core to exactly the View's ``gutter_width`` cells.
    """

    number: int  # Buffer line index
    runs: tuple[Run, ...]
    gutter: tuple[Run, ...] = ()


@dataclass(frozen=True, slots=True)
class ViewFrame:
    """Everything needed to draw one View. Fill ``area`` with
    ``Frame.styles[base]``, then draw each Line: its gutter in the first
    ``gutter_width`` cells and its runs after them, clipped to ``area``.
    The mode line, if there is one, is the last row of ``area``.
    """

    view: ViewId
    area: Rect
    base: int
    lines: tuple[Line, ...]  # top to bottom
    gutter_width: int = 0
    mode_line: tuple[Run, ...] | None = None


class CursorShape(StrEnum):
    BLOCK = "block"
    BAR = "bar"
    UNDERLINE = "underline"


@dataclass(frozen=True, slots=True)
class Cursor:
    """The terminal cursor: the active View's primary cursor. Other cursors
    are drawn by the core as the ``cursor-secondary`` face.
    """

    row: int
    col: int
    shape: CursorShape = CursorShape.BLOCK


@dataclass(frozen=True, slots=True)
class Bar:
    """Something the core draws around Views: a separator line, a row of
    tabs, or a title row. Fill ``area`` with ``Frame.styles[style]``, then
    draw ``runs`` from its top-left cell, clipped to ``area``.
    """

    area: Rect
    style: int
    runs: tuple[Run, ...] = ()


@dataclass(frozen=True, slots=True)
class Frame:
    """A complete snapshot. A Client can draw it without having seen any
    earlier output, and needs no knowledge of Layouts, faces or prompts.

    Draw order: ``views``, ``bars``, ``floats`` (in order), ``echo``.

    - ``views`` holds only Views that are showing; a View behind another
      tab is left out.

    - ``styles`` is this Frame's style table; index 0 is the default style.
    - ``echo`` is the Echo Area: the active Prompt's View, or the latest
      message. Candidate lists are ordinary Views drawn by a Plugin.
    - ``active`` is the View that has focus. It may be in ``views``,
      ``floats`` or ``echo``.
    - ``cursor`` is None when the cursor is hidden or off screen.

    A new Frame is scheduled by any state change visible through the
    interfaces (text, Selections, scroll, layers, Settings, prompt).
    """

    frame_id: int
    last_input_seq: int
    styles: tuple[ResolvedStyle, ...]
    views: tuple[ViewFrame, ...]
    echo: ViewFrame
    active: ViewId
    bars: tuple[Bar, ...] = ()
    floats: tuple[ViewFrame, ...] = ()  # hidden floats are left out
    cursor: Cursor | None = None


@dataclass(frozen=True, slots=True)
class Clipboard:
    """Sent once per ``set_clipboard`` call, separately from Frames."""

    text: str


@dataclass(frozen=True, slots=True)
class Exit:
    reason: str


type ServerOutput = Frame | Clipboard | Exit


# --- session -----------------------------------------------------------------


class ProtocolMismatch(Exception):
    pass


class Session(Protocol):
    """One attached Client.

    Inputs are numbered 1, 2, 3, ... in the order they're sent. Frames are
    latest-wins: a slow Client may skip Frames, but always gets the newest
    one eventually. Clipboard and Exit are never dropped.
    """

    @property
    def id(self) -> ClientId: ...

    async def send(self, input: ClientInput) -> int:
        """Queue an input and return its sequence number."""
        ...

    def output(self) -> AsyncIterator[ServerOutput]:
        """Yields the current Frame immediately, then each new output. Ends
        after Exit, or when the session closes. Everything yielded has had
        the text-safety rules above applied.
        """
        ...

    async def close(self) -> None:
        """Detach this Client. Its Floating Views close; Buffers stay open."""
        ...


class Core(Protocol):
    async def attach(self, hello: Hello) -> Session:
        """Raises ProtocolMismatch if ``hello.protocol_version`` isn't supported."""
        ...


async def start_core(*, config_dir: Path | None) -> Core:
    """Start a core in this process. It loads ``config_dir/init.py`` as the
    ``user`` Plugin (see ``plugin.UserApi``). Used by tests and by the
    socket server.

    If ``init.py`` raises, the core still starts, with the bundled default
    Plugins, and shows the traceback in a Buffer. ``config_dir=None`` skips
    ``init.py`` and starts with the same defaults (``--no-init``).
    """
    raise NotImplementedError


async def connect(socket: Path) -> Core:
    """Connect to a core over its Unix socket. The returned ``Core`` speaks
    the protobuf contract; Clients can't tell it from an in-process core.

    Raises PermissionError unless the socket is owned by the current user
    with mode ``0600``. The server also checks each peer's user id
    (SO_PEERCRED) and refuses any other user.
    """
    raise NotImplementedError
