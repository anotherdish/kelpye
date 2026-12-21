"""The Client contract, as core-side types.

``proto/kelpye/v1/editor.proto`` is the wire form of these types. The two are
converted only at the wire, the user-only Unix socket behind ``serve`` and
``connect``. Clients such as the desktop Client are launchers that attach
through ``Core``; they aren't Plugins.

Input loop:

- Inputs (``ClientInput``) are handled one at a time, in order, with keys
  fed by ``Keyboard.feed`` in the same queue. A command started from input
  runs as its own task, and the Client tracks every such run. After each
  input the loop waits until every tracked run has finished or is waiting
  for the user (a prompt or ``read_key``), so a waiting command never holds
  up the keys that answer it, and one that resumes finishes before the
  next input is handled.
- C-g cancels the newest running command's task as soon as it is sent, in
  process or over the wire, even behind other inputs (``Session.send``);
  that C-g then does nothing more when its turn comes.
- ``Frame.last_input_seq`` means every input up to and including that
  sequence number has been fully handled.
- A ``Mouse`` is turned into a mouse key (see ``keymap.KeyChord``) and
  dispatched like a key, through Transient Keymaps and then the Keymaps of
  the View under the pointer (see ``keymap``). The core works out what was hit; Clients send only
  Cells. Drags are latest-wins: if several are waiting, only the newest is
  handled. A Mouse outside the window is dropped.
- A ``TextInput`` goes through the keyboard like a key: one code point is
  handled exactly as ``Key(KeyChord(c), text=c)``, and longer text goes to
  Keymap defaults (see ``keymap``). A ``CloseRequested`` runs
  ``core_settings.CLOSE_COMMAND``.
- A ``WindowFocus`` publishes ``WindowFocusChanged``. A ``Resize`` whose
  ``dark`` differs from the Client's last one publishes ``AppearanceChanged``.
- Files named in ``Hello.visit`` are opened by the ``files-visit`` Command,
  run as the Client's first input, before anything it sends. With
  ``Hello.wait`` the core then waits for them as for a ``Visit`` with
  ``wait`` (``ui/visit.py``) and sends ``VisitDone``.

Reports (``ClientReport``) are about Embeds, Tunnels and the clipboard. They
aren't numbered and are handled outside the input loop, so a busy command
never holds up a Page's messages or an asset download. A Client writes its
inputs ahead of any reports it has waiting, so a Page that floods its
channel can't delay a key.

Tunnels. A Tunnel carries TCP connections from a loopback port on the
Client's machine to a port on a Host (``ClientContext.open_tunnel``). The
core asks the Client to listen (``TunnelListen``); the Client numbers each
connection it accepts (``TunnelConnected``), and the core connects it with
``Host.connect_tcp``. Bytes travel as ``TunnelData`` in both directions,
under a window per connection and direction: a sender never has more than
``TUNNEL_WINDOW_BYTES`` sent that the receiver hasn't yet acknowledged with
``TunnelAck``, which the receiver sends once it has written those bytes to
its socket. So neither side stops reading the shared stream for one slow
connection, and neither side's memory grows past the window.

Keys always come to the core first. During Pass-through
(``Frame.pass_through``) the Client checks each key against the escape
chords and sends a match to the core as a ``Key``; every other key goes to
the Embed. Pointer input over a Page or a Browser goes to its web view, and
a press is also sent as a ``Mouse`` so the core can focus the View.

Text safety. Text can come from untrusted files, file names, web pages and
remote hosts, so every string in every ``ServerOutput`` is made safe once,
where it leaves the core (``Session.output``), in process and over the
wire:

- C0 controls, DEL and C1 controls become caret notation such as ``^[``
  (the core has already expanded tabs, to ``core_settings.TAB_WIDTH``).
- Lone surrogates become U+FFFD.
- Bidirectional-override and zero-width characters are shown visibly, as
  ``<U+202E>``, so text can't be displayed differently from what it is.

The exceptions are delivered unchanged, except that lone surrogates still
become U+FFFD, since UTF-8 can't carry them: ``Clipboard.text``, capped at
``MAX_CLIPBOARD_BYTES``; ``EmbedPost.json``, which only a Page's script
reads; and asset, Screencast and Tunnel bytes, which are never text. A
Client reached through ``connect`` applies the same rules again to what it
receives.

The core keeps every message under ``MAX_MESSAGE_BYTES``: it truncates run
text, and sends assets in chunks of at most ``CHUNK_BYTES``. A Client must
do the same with what it sends.

Neither side takes the other's word for a limit. The core checks every
report against the limits here and in ``embed``, and a Client checks
everything the core sends, because a core may one day run on another
machine.

The core computes all geometry. Positions and sizes are in Cells of the
Client's base font, and are absolute window coordinates unless stated
otherwise. Each grapheme cluster of a Run's text takes the Cells
``cells.graphemes`` gives it, one or two; a Client splits each Run into
clusters on its own, starting at the Cell after the previous Run.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, NewType, Protocol

from kelpye.interfaces.ui.embed import BrowserAction, BrowserState, EmbedId, EmbedInput, EmbedKind
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod, check_text
from kelpye.interfaces.ui.style import UnderlineStyle
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import UserApi
    from kelpye.interfaces.ui.agent import AgentChannel, AgentHello, Peer
    from kelpye.interfaces.ui.visit import Visit, Visiting

PROTOCOL_VERSION = 9
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_COLS, MAX_ROWS = 1024, 512
"""The largest window, in Cells. The core lays out no more than this
whatever size a ``Hello`` or ``Resize`` gives, so a Frame stays well under
``MAX_MESSAGE_BYTES``. A Client with a larger window reports the maximum;
the wire refuses a larger size."""
MAX_PENDING_INPUTS = 1024
"""The most inputs a Session holds unhandled. ``Session.send`` waits while
that many are waiting. Over the wire, a Client may have as many again sent
but not yet taken in; past that it gets ``Exit`` and is detached."""
MAX_PENDING_OUTPUTS = 4096
"""The most outputs a Session holds unwritten. A Client that falls further
behind gets ``Exit`` and is detached."""
MAX_VISIT = 64
"""The most files one ``Hello`` or ``Visit`` may name."""
MAX_PATH_BYTES = 4096
"""The longest path in ``Hello`` or ``Visit``, in UTF-8 bytes."""
HANDSHAKE_SECONDS = 5.0
"""How long the wire waits for ``Hello`` or ``AgentHello``, and then for
its answer; an ``AgentHello``'s answer may take ``agent.ATTACH_SECONDS``
more, the time the user has to approve it."""
MAX_CLIPBOARD_BYTES = 1024 * 1024
CHUNK_BYTES = 256 * 1024
"""The most asset or Tunnel bytes in one message."""
TUNNEL_WINDOW_BYTES = 512 * 1024
"""The most bytes of one Tunnel connection, in one direction, sent and not
yet acknowledged with ``TunnelAck``."""
MAX_TUNNELS = 16
"""The most Tunnels open, or opening, for one Client."""
MAX_TUNNEL_CONNS = 64
"""The most Tunnel connections open for one Client, all its Tunnels together."""
TUNNEL_LISTEN_SECONDS = 5.0
"""How long the core waits for ``TunnelListening``."""
TUNNEL_CONNECT_SECONDS = 10.0
"""How long the core waits for ``Host.connect_tcp`` for one connection."""
BROWSER_ASK_SECONDS = 60.0
"""How long a ``BrowserAsk`` waits for its answer, from when the core
receives it. Both sides then refuse it on their own."""
BROWSER_PERMISSIONS = frozenset(
    {"camera", "microphone", "camera-and-microphone", "location", "notifications", "clipboard-read", "screen-capture"}
)
"""The permissions a Browser can ask for. The core words the question
itself; a page's own text never reaches it."""
MAX_PENDING_EMBED_MESSAGES = 64
"""The most ``EmbedMessage`` reports a Client holds unsent for one instance."""
MAX_PAGE_MEMORY_BYTES = 1024 * 1024 * 1024
"""The most memory one Page instance's web view may use."""

ClientId = NewType("ClientId", str)
TunnelId = NewType("TunnelId", int)


# --- client → core: inputs ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hello:
    """The Client's window and what it can show.

    ``width`` and ``height`` are in Cells. ``cell_width`` and
    ``cell_height`` are the size of one Cell in logical pixels, and
    ``scale`` is device pixels per logical pixel. ``dark`` is whether the
    desktop prefers a dark appearance, or None if the Client can't tell.
    ``embeds`` is the Embed kinds it can draw; for any other kind the core
    shows the Embed's text alternative.

    ``visit`` names files to open in this Client's window, absolute or
    relative to ``cwd``, the Client's working directory on the core's
    local Host. At most ``MAX_VISIT``; each path, and ``cwd``, at most
    ``MAX_PATH_BYTES`` with no NUL; ``cwd`` must be absolute when ``visit``
    isn't empty. ``wait`` (only with ``visit``) asks for ``VisitDone`` once
    the files are finished, as for ``Visit.wait``. A Hello that breaks
    these raises ValueError.
    """

    protocol_version: int
    client_name: str
    width: int
    height: int
    cell_width: float
    cell_height: float
    scale: float = 1.0
    dark: bool | None = None
    embeds: frozenset[EmbedKind] = frozenset()
    cwd: str = ""
    visit: tuple[str, ...] = ()
    wait: bool = False

    def __post_init__(self) -> None:
        check_paths(self.cwd, self.visit)
        if self.wait and not self.visit:
            raise ValueError("wait needs files to visit")


def check_paths(cwd: str, files: tuple[str, ...]) -> None:
    """Raise ValueError unless ``files`` and ``cwd`` keep the limits of ``Hello.visit``."""
    if len(files) > MAX_VISIT:
        raise ValueError(f"more than {MAX_VISIT} files to visit")
    for path in (cwd, *files):
        if "\0" in path or len(path.encode("utf-8", "surrogatepass")) > MAX_PATH_BYTES:
            raise ValueError("a path holds NUL or is longer than MAX_PATH_BYTES")
    if any(not p for p in files):
        raise ValueError("an empty path to visit")
    if files and not cwd.startswith("/"):
        raise ValueError("cwd must be absolute when there are files to visit")


@dataclass(frozen=True, slots=True)
class Resize:
    """Sent when the window, the font metrics, the scale or the desktop's
    appearance change. Applying a new ``Frame.font`` normally leads to one.
    ``dark`` is as in ``Hello``, and replaces it.
    """

    width: int
    height: int
    cell_width: float
    cell_height: float
    scale: float = 1.0
    dark: bool | None = None


MAX_TEXT_INPUT = 4096
"""Code points in one ``TextInput``."""


@dataclass(frozen=True, slots=True)
class TextInput:
    """Text committed by an input method or a dead key. Raises ValueError
    for empty text, a control character, or more than ``MAX_TEXT_INPUT``
    code points.
    """

    text: str

    def __post_init__(self) -> None:
        check_text(self.text, MAX_TEXT_INPUT)


@dataclass(frozen=True, slots=True)
class WindowFocus:
    focused: bool


@dataclass(frozen=True, slots=True)
class CloseRequested:
    """The user asked the window system to close the window. The Client
    keeps it open until the core sends ``Exit``.
    """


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

    ``clicks`` counts a PRESS among quick presses of the same button at the
    same Cell: 2 for a double click, 3 for a triple click, by the platform's
    double-click interval, which only the Client knows. It is 1 for other
    kinds. A PRESS with 2 or 3 is the key ``double-mouse-N`` or
    ``triple-mouse-N``; the decoder clamps it to 1-3.
    """

    kind: MouseKind
    row: int
    col: int
    button: int = 0
    mods: Mod = Mod.NONE
    clicks: int = 1


type ClientInput = Key | Mouse | Resize | TextInput | WindowFocus | CloseRequested


# --- client → core: reports --------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClipboardText:
    """The answer to a ``ClipboardRead``. ``text`` is None if the clipboard
    holds no text or is larger than ``MAX_CLIPBOARD_BYTES``.
    """

    request: int
    text: str | None


@dataclass(frozen=True, slots=True)
class AssetRequest:
    """Ask for an asset the Client doesn't have. The core answers with the
    whole asset as ``AssetChunk`` messages in order, or with an
    ``AssetError``. It serves only hashes named by the current revision of
    an Embed it has opened for this Client, and ignores a request for an
    asset it is already sending.
    """

    sha256: str


@dataclass(frozen=True, slots=True)
class EmbedReady:
    """The instance is showing the content of ``revision``."""

    embed: EmbedId
    view: ViewId
    revision: int


@dataclass(frozen=True, slots=True)
class EmbedGone:
    """The Client ended an instance by itself, ready or not. The core shows
    the text alternative there, stops placing it, and calls the owner's
    ``EmbedHandler.on_gone`` with ``reason``. The reasons:

    - its web view crashed;
    - a Page used more than ``MAX_PAGE_MEMORY_BYTES``, or had more than
      ``MAX_PENDING_EMBED_MESSAGES`` messages waiting to be sent;
    - what the core sent for it broke a limit (see ``AssetRef``).
    """

    embed: EmbedId
    view: ViewId
    reason: str


@dataclass(frozen=True, slots=True)
class EmbedMessage:
    """A Page's script called ``kelpye.post``. ``json`` is the encoded message."""

    embed: EmbedId
    view: ViewId
    json: str


@dataclass(frozen=True, slots=True)
class EmbedLink:
    """The user clicked a link in a Page. The Page didn't navigate. A
    Client sends this only for a navigation the user started; one started
    by script is refused without a report.
    """

    embed: EmbedId
    view: ViewId
    url: str


@dataclass(frozen=True, slots=True)
class EmbedInputReport:
    """Input for a Screencast during Pass-through."""

    embed: EmbedId
    view: ViewId
    input: EmbedInput


@dataclass(frozen=True, slots=True)
class BrowserReport:
    """A Browser instance's state changed."""

    embed: EmbedId
    view: ViewId
    state: BrowserState


class BrowserAskKind(StrEnum):
    DOWNLOAD = "download"
    PERMISSION = "permission"


@dataclass(frozen=True, slots=True)
class BrowserAsk:
    """A Browser instance wants to download a file or use a permission such
    as the camera. ``request`` numbers the ask within the instance.
    ``origin`` is the asking page's origin. ``detail`` is the suggested
    file name for DOWNLOAD, and one of ``BROWSER_PERMISSIONS`` for
    PERMISSION.

    The Client waits for a ``BrowserAnswer`` and refuses by itself after
    ``BROWSER_ASK_SECONDS``. The core refuses at once an ask it can't show
    safely (an origin that isn't http or https, an unknown permission, too
    many asks waiting, or the same ask refused within the last minute),
    and asks the user only while the instance's View is active (see
    ``embed.Browser``).
    """

    request: int
    embed: EmbedId
    view: ViewId
    kind: BrowserAskKind
    origin: str
    detail: str


@dataclass(frozen=True, slots=True)
class TunnelListening:
    """The answer to a ``TunnelListen``. ``port`` is the port the Client is
    listening on at ``127.0.0.1``, or None if it couldn't listen. A port
    outside 1-65535 counts as None.
    """

    tunnel: TunnelId
    port: int | None


@dataclass(frozen=True, slots=True)
class TunnelConnected:
    """A local program connected to the Tunnel's port. ``conn`` numbers the
    connection within the Tunnel: each is larger than the last, so a number
    is never used twice. The core answers a number it has already seen, or
    one past ``MAX_TUNNEL_CONNS`` open connections, with
    ``TunnelClosed(reset=True)``, as it does when ``Host.connect_tcp`` fails.
    The Client may send data for the connection at once; the core holds it
    until it has connected.
    """

    tunnel: TunnelId
    conn: int


@dataclass(frozen=True, slots=True)
class TunnelData:
    """Bytes for one Tunnel connection, in either direction, at most
    ``CHUNK_BYTES``. A sender never has more than ``TUNNEL_WINDOW_BYTES``
    unacknowledged, and stops reading its socket while the window is full.
    The core resets (``TunnelClosed(reset=True)``) a connection whose Client
    breaks the window, sends more than ``CHUNK_BYTES`` at once, or sends
    after its own ``TunnelClosed``.
    """

    tunnel: TunnelId
    conn: int
    data: bytes


@dataclass(frozen=True, slots=True)
class TunnelAck:
    """In either direction: the receiver has written ``bytes`` more of this
    connection's data to its socket, so the sender may send that many more.
    An ack for more than is outstanding resets the connection.
    """

    tunnel: TunnelId
    conn: int
    bytes: int


@dataclass(frozen=True, slots=True)
class TunnelClosed:
    """In either direction. With ``reset`` False, the sender will send no
    more data (a half-close, like TCP's FIN), and the receiver passes the
    end on after the data before it; the connection ends once both sides
    have sent it. With ``reset`` True, the connection is gone both ways and
    data not yet written is dropped.
    """

    tunnel: TunnelId
    conn: int
    reset: bool = False


MAX_CAPTURE_TEXT_BYTES = 256 * 1024
MAX_CAPTURE_IMAGE_BYTES = 2 * 1024 * 1024
CAPTURE_SECONDS = 5.0
"""How long the core waits for an ``EmbedCaptured``."""


@dataclass(frozen=True, slots=True)
class EmbedCaptured:
    """The answer to ``EmbedCapture``. ``text`` is the page's visible text,
    at most ``MAX_CAPTURE_TEXT_BYTES``; ``image`` is a screenshot of the
    instance, scaled down to at most ``MAX_CAPTURE_IMAGE_BYTES``. Either is
    None if the Client couldn't get it, and a Client that can't capture
    answers with both None. The core treats text over its cap, an image
    over its cap, or a ``media_type`` outside ``embed.IMAGE_TYPES`` as
    None.
    """

    request: int
    text: str | None
    image: bytes | None
    media_type: str = "image/png"


type ClientReport = (
    ClipboardText
    | AssetRequest
    | EmbedReady
    | EmbedGone
    | EmbedMessage
    | EmbedLink
    | EmbedInputReport
    | BrowserReport
    | BrowserAsk
    | TunnelListening
    | TunnelConnected
    | TunnelData
    | TunnelAck
    | TunnelClosed
    | EmbedCaptured
)


# --- core → client: Frames ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedStyle:
    """A concrete style, with every face already applied. Colours are
    ``"#rrggbb"``. The core has already swapped them for a reversed face.
    ``underline_color`` None means the fg.
    """

    fg: str
    bg: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    underline_style: UnderlineStyle = UnderlineStyle.STRAIGHT
    underline_color: str | None = None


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
    """One visible row of text, drawn at ``row`` within the View's ``text``.
    Consecutive rows with one ``number`` are one Buffer line wrapped
    (``ui.wrap``). Rows between Lines are reserved for Embeds. ``runs`` cover only the
    visible columns; Selections, secondary cursors and Virtual Text are
    already applied. ``gutter`` is padded by the core to exactly the View's
    ``gutter_width`` cells.
    """

    row: int
    number: int  # Buffer line index, or -1 for a row the core draws (a Floating View or Terminal row)
    runs: tuple[Run, ...]
    gutter: tuple[Run, ...] = ()


@dataclass(frozen=True, slots=True)
class EmbedPlacement:
    """Where to draw one instance: the instance of ``embed`` in this View.

    ``area`` is the instance's whole rectangle; its ``top`` and ``left``
    can be negative or beyond the View when it is partly scrolled out.
    Draw only the part inside ``clip``. The Client never draws an Embed
    outside ``clip``.
    """

    embed: EmbedId
    area: Rect
    clip: Rect


@dataclass(frozen=True, slots=True)
class Outline:
    """A line stroked just inside a View's ``area`` (ui/chrome.py).
    ``width`` and ``radius`` are logical pixels; the colour is
    ``Frame.styles[style].fg``. The Client rounds ``width`` to at least one
    device pixel and draws at most half a cell of it, and clamps
    ``radius`` to half the area's shorter side. A Client that can't draw
    pixels draws box characters in the View's outermost padding cells
    instead (rounded corners when ``radius > 0``), or nothing where there
    is no padding.
    """

    width: int
    radius: int
    style: int


@dataclass(frozen=True, slots=True)
class ViewFrame:
    """Everything needed to draw one View. With an Outline, clip what
    follows to ``area`` with its corners rounded by ``outline.radius``,
    leaving what is beneath the corners as it is. Fill ``area`` with
    ``Frame.styles[base]``, then draw each Line at ``text.top + row``: its
    gutter in the first ``gutter_width`` cells from ``text.left`` and its
    runs after them, clipped to ``text``. Then draw ``embeds``. The mode
    line, if there is one, is the last row of ``area``, at its full
    width. Draw ``outline`` last, over everything in ``area``. A native
    Embed widget that ignores the clip may square a corner it reaches.

    ``text`` lies inside ``area``; it equals ``area`` minus header rows
    and the mode line when the View has no padding. A Floating View's
    header rows are its own Lines, so its ``text`` includes them. Only ``Line.row`` is
    relative to ``text``: ``area``, ``EmbedPlacement``, ``Cursor`` and
    ``Bar`` positions are in window Cells. A decoder rejects a ViewFrame
    without ``text``.
    """

    view: ViewId
    area: Rect
    base: int
    lines: tuple[Line, ...]  # top to bottom
    text: Rect
    gutter_width: int = 0
    mode_line: tuple[Run, ...] | None = None
    embeds: tuple[EmbedPlacement, ...] = ()
    outline: Outline | None = None


class CursorShape(StrEnum):
    BLOCK = "block"
    BAR = "bar"
    UNDERLINE = "underline"


@dataclass(frozen=True, slots=True)
class Cursor:
    """The active View's primary cursor. Other cursors are drawn by the
    core as the ``cursor-secondary`` face.
    """

    row: int
    col: int
    shape: CursorShape = CursorShape.BLOCK


@dataclass(frozen=True, slots=True)
class Bar:
    """Something the core draws around Views: a separator line, a row of
    tabs, a title row, an owner label, the Pass-through row, or a Browser's
    address row. Fill
    ``area`` with ``Frame.styles[style]``, then draw ``runs`` from its
    top-left cell, clipped to ``area``.
    """

    area: Rect
    style: int
    runs: tuple[Run, ...] = ()


@dataclass(frozen=True, slots=True)
class Size:
    """A window size in Cells, from 1 by 1 to ``MAX_COLS`` by ``MAX_ROWS``."""

    width: int
    height: int

    def __post_init__(self) -> None:
        if not (1 <= self.width <= MAX_COLS and 1 <= self.height <= MAX_ROWS):
            raise ValueError("a Size is outside 1 by 1 to MAX_COLS by MAX_ROWS")


@dataclass(frozen=True, slots=True)
class Font:
    """The base font, from ``core_settings.FONT_FAMILY`` and ``FONT_SIZE``.
    The Client substitutes a monospace font if it doesn't have the family.
    """

    family: str
    size: float  # points


@dataclass(frozen=True, slots=True)
class PassThrough:
    """Keys go to this instance. A key matching one of ``escape`` is sent
    to the core as a ``Key`` and not to the Embed. A Client treats C-g as
    an escape whether or not ``escape`` lists it.

    The same Frame has a ``Bar`` on the instance's View saying so (see
    ``Keyboard.pass_through``).
    """

    embed: EmbedId
    view: ViewId
    escape: tuple[KeyChord, ...]


@dataclass(frozen=True, slots=True)
class Frame:
    """A complete snapshot of the text and the arrangement. A Client can
    draw it without having seen any earlier Frame, and needs no knowledge
    of Layouts, faces or prompts.

    Draw order: ``backdrop``, ``views``, ``bars``, ``floats`` (in order),
    ``echo``. A Floating View is drawn above every Embed beneath it.

    - ``backdrop`` fills the whole window first: ``Frame.styles[backdrop]``'s
      bg shows in gaps, margins and outside rounded corners
      (``separator`` face, ui/chrome.py).

    - ``views`` holds only Views that are showing; a View behind another
      tab is left out.

    - ``styles`` is this Frame's style table; index 0 is the default style.
    - ``echo`` is the Echo Area: the active Prompt's View, or the latest
      message. Candidate lists are ordinary Views drawn by a Plugin.
    - ``active`` is the View that has focus. It may be in ``views``,
      ``floats`` or ``echo``.
    - ``cursor`` is None when the cursor is hidden or off screen, or the
      active View isn't focusable (``ui.focusable``).
    - An Embed named in a placement has been opened by an earlier
      ``EmbedOpen``.
    - ``initial_size`` is ``core_settings.INITIAL_SIZE``: the size a Client
      gives a new window before it first shows it. A Client ignores it
      after that.

    Instances. A Client creates the instance of an Embed in a View the
    first time a Frame places it there, and starts fetching its assets
    then. Until the instance is ready the Client draws nothing for it, so
    whatever the Frame draws beneath shows. An instance with no placement
    in this Frame is hidden, not ended: it keeps its state. A hidden Page
    is frozen, so its scripts and timers don't run, and an ``EmbedPost``
    for it waits until it is placed again. An instance ends on
    ``EmbedClose`` or when the Client sends ``EmbedGone``; a later
    placement of the same Embed in that View is a new instance.

    A new Frame is scheduled by any state change visible through the
    interfaces (text, Selections, scroll, layers, Embeds, Settings, prompt).
    """

    frame_id: int
    last_input_seq: int
    styles: tuple[ResolvedStyle, ...]
    views: tuple[ViewFrame, ...]
    echo: ViewFrame
    active: ViewId
    font: Font
    backdrop: int = 0
    bars: tuple[Bar, ...] = ()
    floats: tuple[ViewFrame, ...] = ()  # hidden floats are left out
    cursor: Cursor | None = None
    pass_through: PassThrough | None = None
    initial_size: Size = Size(100, 36)


# --- core → client: everything else ------------------------------------------


@dataclass(frozen=True, slots=True)
class Clipboard:
    """Put ``text`` on the system clipboard. Sent once per ``set_clipboard`` call."""

    text: str


@dataclass(frozen=True, slots=True)
class ClipboardRead:
    """Ask for the system clipboard's text; answered by ``ClipboardText``."""

    request: int


@dataclass(frozen=True, slots=True)
class AssetRef:
    """One asset of an Embed. ``sha256`` is lowercase hex. A Client may keep
    assets it has fetched, keyed by hash, and must check the hash of
    anything it uses.

    A Client refuses an Embed, with ``EmbedGone``, if a ``path`` is absolute
    or contains ``..``, a ``size`` is over ``embed.MAX_ASSET_BYTES``, the
    sizes together are over ``embed.MAX_EMBED_BYTES``, or an asset's chunks
    add up to more than its ``size``.
    """

    path: str
    sha256: str
    size: int
    media_type: str


@dataclass(frozen=True, slots=True)
class OpenImage:
    image: AssetRef


@dataclass(frozen=True, slots=True)
class OpenPage:
    """``assets`` are the Page's files and ``entry`` is the path loaded
    first. ``scripts`` says whether scripts run and the channel exists.
    """

    entry: str
    assets: tuple[AssetRef, ...]
    scripts: bool = False


@dataclass(frozen=True, slots=True)
class OpenBrowser:
    """``url`` is where a new instance starts. On a higher revision,
    existing instances navigate to it.
    """

    url: str


@dataclass(frozen=True, slots=True)
class OpenScreencast:
    """Pictures arrive as ``ScreencastFrame``."""


@dataclass(frozen=True, slots=True)
class EmbedOpen:
    """Declare an Embed, or replace its content when ``revision`` is higher
    than the one the Client has. Sent before any Frame that places it, and
    again to a Client that attaches later.

    On a higher revision a Client abandons any load of the older one, and
    each instance is ready again only once it sends ``EmbedReady`` for the
    new revision. The core ignores an ``EmbedReady`` for any other.

    ``label`` is the Embed owner's Owner Label, if it has one. The core draws the
    label itself, outside the Embed; a Client uses it only for the
    instance's accessible name.
    """

    embed: EmbedId
    revision: int
    alt: str
    content: OpenImage | OpenPage | OpenBrowser | OpenScreencast
    label: str | None = None


@dataclass(frozen=True, slots=True)
class EmbedClose:
    """End the instance of ``embed`` in ``view``, or every instance when
    ``view`` is None, which also forgets the Embed.

    The core sends it for one View as soon as nothing places the Embed
    there any more: ``View.set_embed`` replaced or removed it, its
    ``EmbedBlock`` was removed or its line deleted, or the View closed or
    now shows another Buffer. Scrolling an instance out of sight, or its
    View going behind a tab, only hides it.
    """

    embed: EmbedId
    view: ViewId | None = None


@dataclass(frozen=True, slots=True)
class AssetChunk:
    """The next part of an asset, answering an ``AssetRequest``. Chunks of
    one asset arrive in order; it is complete at its ``AssetRef.size``.
    """

    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class AssetError:
    """The core won't serve this hash to this Client."""

    sha256: str
    reason: str


@dataclass(frozen=True, slots=True)
class EmbedPost:
    """Deliver ``json`` to ``kelpye.onmessage`` in one Page instance, in the
    order sent. Sent only after that instance's ``EmbedReady``. If the
    script hasn't set ``kelpye.onmessage`` yet, the Client holds the message
    until it does.
    """

    embed: EmbedId
    view: ViewId
    json: str


@dataclass(frozen=True, slots=True)
class ScreencastFrame:
    """The newest picture for every instance of a Screencast. Latest-wins,
    like Frames. ``media_type`` is one of ``embed.IMAGE_TYPES``.
    """

    embed: EmbedId
    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class BrowserCommand:
    """Act on one Browser instance. ``url`` is set for NAVIGATE."""

    embed: EmbedId
    view: ViewId
    action: BrowserAction
    url: str = ""


@dataclass(frozen=True, slots=True)
class BrowserAnswer:
    """The answer to a ``BrowserAsk``. The Client ignores an answer for a
    request or instance it no longer has. When ``allow`` is True:

    - DOWNLOAD: the Client saves the file in its downloads directory under
      the suggested name's last path component, never overwrites a file
      (it adds a numbered suffix), and never opens it.
    - PERMISSION: granted to that origin for that permission until the
      Client process exits. Grants are never written to disk.
    """

    request: int
    allow: bool


@dataclass(frozen=True, slots=True)
class TunnelListen:
    """Listen for a new Tunnel on ``127.0.0.1``, never another address, on
    a port the system picks; answered by ``TunnelListening``.
    """

    tunnel: TunnelId


@dataclass(frozen=True, slots=True)
class TunnelStop:
    """Stop listening and close the Tunnel's connections."""

    tunnel: TunnelId


@dataclass(frozen=True, slots=True)
class Exit:
    """The session is over. ``error`` is False when the Client was closed
    on purpose (``Session.close``, ``ClientContext.detach``, the core
    exiting) and True when the core detached it for a failure: it fell
    behind (``MAX_PENDING_OUTPUTS``, ``MAX_PENDING_INPUTS``), broke the
    wire contract, or its Hello was refused. A Client closes its window on
    the first and shows that it is disconnected on the second.
    """

    reason: str
    error: bool = False


@dataclass(frozen=True, slots=True)
class VisitDone:
    """The files of ``Hello.visit`` with ``wait`` are finished: ``ok`` is
    False if any was aborted (``visit-cancel``). Sent once, on the main queue.
    """

    ok: bool


@dataclass(frozen=True, slots=True)
class EmbedCapture:
    """Ask what one Browser instance shows, for an Agent Session's
    ``PluginApi.read_embed``. Answered by ``EmbedCaptured`` within
    ``CAPTURE_SECONDS``; the core treats no answer as both None. This lets
    the core, and so an Agent Session, read the user's Browser, which the
    user chose knowingly (CONTEXT.md: Browser).
    """

    request: int
    embed: EmbedId
    view: ViewId


type ServerOutput = (
    Frame
    | Clipboard
    | ClipboardRead
    | EmbedOpen
    | EmbedClose
    | AssetChunk
    | AssetError
    | EmbedPost
    | ScreencastFrame
    | BrowserCommand
    | BrowserAnswer
    | TunnelListen
    | TunnelData
    | TunnelAck
    | TunnelClosed
    | TunnelStop
    | EmbedCapture
    | VisitDone
    | Exit
)
"""The core writes these from two queues, each in the order it was filled.

- The main queue holds everything but bulk data. Queuing a Frame removes
  any Frame still waiting in it, so a Client gets only the newest Frame and
  never one older than a message already written. ``TunnelAck`` goes here,
  merged with one still waiting for the same connection.
- The bulk queue holds ``AssetChunk``, ``AssetError``, ``ScreencastFrame``,
  ``TunnelData`` and ``TunnelClosed``. Queuing a ``ScreencastFrame``
  removes one still waiting for the same Embed. A Tunnel connection's
  bytes wait as one entry, cut into ``TunnelData`` of at most
  ``CHUNK_BYTES`` as they are written, with its ``TunnelClosed`` after
  the last of them.

The main queue is written first, and one bulk message is written whenever
it is empty, so a Frame never waits behind more than one chunk. A Client
ignores bulk data for an Embed or Tunnel it no longer has.
"""


# --- session -----------------------------------------------------------------


class ProtocolMismatch(Exception):
    pass


class Session(Protocol):
    """One attached Client.

    Inputs are numbered 1, 2, 3, ... in the order they're sent. Frames
    and ``ScreencastFrame`` are latest-wins: a slow Client may skip some,
    but always gets the newest one eventually. No other output is dropped,
    unless the Client falls ``MAX_PENDING_OUTPUTS`` behind: then everything
    waiting is dropped for an ``Exit`` and the session closes.
    """

    @property
    def id(self) -> ClientId: ...

    async def send(self, input: ClientInput) -> int:
        """Queue an input and return its sequence number, given in the
        order ``send`` is called. The core holds at most
        ``MAX_PENDING_INPUTS`` unhandled inputs; ``send`` waits while that
        many are waiting, and waiting sends are queued in the order they
        were numbered. A C-g cancels the busy command before waiting, so it
        always gets through.

        Over the wire the core reads ahead of a full Session, so a C-g
        behind other inputs still cancels the busy command as soon as it
        arrives. A Client more than ``MAX_PENDING_INPUTS`` inputs past a
        full Session gets ``Exit`` and is detached, rather than holding a
        C-g up behind them.

        Raises RuntimeError once the session is closed.
        """
        ...

    async def report(self, report: ClientReport) -> None:
        """Deliver a report. It isn't numbered and doesn't wait for the
        input loop. A report that names an Embed, View, Tunnel or request
        this Client doesn't have is dropped.
        """
        ...

    def output(self) -> AsyncIterator[ServerOutput]:
        """Yields an ``EmbedOpen`` for every Embed placed in this Client's
        Layout and the current Frame, then each new output. Ends
        after Exit, or when the session closes. Everything yielded has had
        the text-safety rules above applied.

        Iterate it once per Session. A Client that needs a fresh start,
        such as after reconnecting, attaches again.
        """
        ...

    async def close(self) -> None:
        """Detach this Client. Every View in its Layout closes, each
        publishing ``ViewClosed``, and so do its Embed instances and
        Tunnels; then ``ClientDetached`` is published. Buffers stay open. Over the wire it returns once the core
        has detached the Client, or after a short timeout.
        """
        ...


class Core(Protocol):
    async def attach(self, hello: Hello) -> Session:
        """Attach a Client. Its Layout starts with one View showing the most
        recently shown listed Buffer, or a new ``*scratch*`` Buffer (owner
        None) if there is none; ``ViewCreated`` and ``ViewFocused`` for that
        View, then ``ClientAttached``, are published, and their sync
        subscribers run before the first Frame. A failed ``user`` Plugin's ``*init-error*`` Buffer, if any,
        is shown instead.

        Raises ProtocolMismatch if ``hello.protocol_version`` isn't
        supported, or, through ``connect``, if the core refused the Hello
        for any other reason.
        """
        ...

    async def attach_agent(self, hello: AgentHello, *, peer: Peer | None = None) -> AgentChannel:
        """Start an Agent Session (``runtime/agent.py``), returning once the
        user has approved it. ``serve`` passes the connecting process as
        ``peer``; a Core from ``connect`` ignores ``peer``, since the
        serving side finds its own.

        If the connection closes, or this call is cancelled, while the user
        is being asked, the prompt is withdrawn.

        Raises AgentRefused (``ui/agent.py``) if the attach is refused; in
        process, ProtocolMismatch for an unsupported ``protocol_version``.
        Through ``connect``, an ``Exit`` before ``AgentWelcome`` raises
        AgentRefused with its reason, and the call waits up to
        ``ATTACH_SECONDS + HANDSHAKE_SECONDS``.
        """
        ...

    async def visit(self, request: Visit, *, peer: Peer | None = None) -> Visiting:
        """Open files in an attached Client's window (``ui/visit.py``), as
        the user. ``serve`` passes the connecting process as ``peer``.

        Raises ProtocolMismatch if ``request.protocol_version`` isn't
        supported, or, through ``connect``, if the core refused the Visit.
        """
        ...

    async def close(self) -> None:
        """Shut the core down: detach every Client, end every Agent Session, unload Plugins in
        reverse activation order (undoing ``UserApi.patch`` patches and
        removing everything they own), then close Hosts. For a Core from
        ``connect``, only its connections close, each as ``Session.close``.
        Calling it twice does nothing.
        """
        ...


async def start_core(
    *,
    config_dir: Path | None,
    state_dir: Path | None = None,
    init: Callable[[UserApi], None | Awaitable[None]] | None = None,
) -> Core:
    """Start a core in this process. It loads ``config_dir/init.py`` as the
    ``user`` Plugin (see ``plugin.UserApi``), first writing a starter
    ``init.py`` there if there is none. Used by tests and,
    through ``serve``, by Clients in other processes.

    ``init``, when given, is the ``user`` Plugin's ``activate`` in place of
    ``config_dir/init.py``, so tests set the core up through the same path
    as the user's own config. It runs with the same authority ``init.py``
    has, so no trust boundary moves. Like ``init.py``, it enables and binds
    only what it says.

    If ``init`` (or ``init.py``) raises, what the ``user`` Plugin registered
    is removed, the traceback is shown in the Init Report (``*init*``),
    and the core runs the starter configuration
    (``kelpye_core_plugins/starter.py``) so the editor still works.
    ``config_dir=None`` with no ``init`` skips ``init.py`` and runs the
    starter (``--no-init``).

    With ``config_dir=None``, nothing is read from or written to disk for
    configuration: no plugin directory and no user config files.

    ``state_dir`` is where Runtime state is saved across restarts, such as
    Workspace Trust (``workspaces.json``); ``kelpye-core serve`` passes
    ``default_state_dir()``. With None it is kept in memory for this core only.
    """
    # Like ``serve`` and ``connect``, an entry point from an interface
    # module into its implementation, imported when called.
    from kelpye.implementations.core.core import start_core as _start_core

    return await _start_core(config_dir=config_dir, state_dir=state_dir, init=init)


def safe_text(text: str, *, buffer_text: bool = False) -> str:
    """``text`` as the text-safety rules above deliver it: controls in caret
    notation, lone surrogates as U+FFFD, format characters as ``<U+XXXX>``.
    With ``buffer_text``, a zero-width joiner between two pictographs stays,
    as in a ``Line``'s runs. Idempotent. For anything shown to an agent as
    display text.
    """
    from kelpye.implementations.textsafe import sanitize

    return sanitize(text, join_emoji=buffer_text)


# --- the wire ------------------------------------------------------------------


def default_state_dir() -> Path:
    """``$XDG_STATE_HOME/kelpye``, by default ``~/.local/state/kelpye``:
    what the core keeps across restarts. Nothing is created."""
    base = os.environ.get("XDG_STATE_HOME", "")
    return (Path(base) if os.path.isabs(base) else Path.home() / ".local" / "state") / "kelpye"


def default_socket() -> Path:
    """``$XDG_RUNTIME_DIR/kelpye/core.sock``, or ``<tempdir>/kelpye-<uid>/core.sock``
    when ``XDG_RUNTIME_DIR`` is unset. Nothing is created.
    """
    from kelpye.implementations.wire.unix import default_socket as _default_socket

    return _default_socket()


class Server(Protocol):
    """A core being served on a Unix socket, from ``serve``."""

    @property
    def socket(self) -> Path:
        """The socket's path, with its directory resolved."""
        ...

    async def close(self) -> None:
        """Stop accepting, close every connection (each one's Session
        closes, as ``Session.close``), remove the socket and release its
        lock. The core stays up; close the Server before the core. Calling
        it twice does nothing.
        """
        ...


async def serve(core: Core, socket: Path) -> Server:
    """Expose ``core`` on a Unix socket only this user can reach. One
    connection is one Session, one Agent Session or one Visit, chosen by
    its first message: ``Hello``, then ``Welcome`` or ``Exit``, then the two
    streams; ``AgentHello``, then ``AgentWelcome`` once the user approves or
    ``Exit`` (``proto/kelpye/v1/editor.proto``, ``ui/agent.py``); or
    ``Visit``, then ``Visited`` or ``Exit`` (``ui/visit.py``). An agent's or
    a Visit's peer process is looked up for ``Core.attach_agent`` and
    ``Core.visit``.

    ``socket`` must be absolute. Its directory is created with mode 0700 if
    missing, and must be a directory owned by this user with no group or
    other permission bits. Every directory above it must belong to root or
    this user and, if others can write to it, have the sticky bit. The
    socket is created with mode 0600. A socket left at the path by a core
    that is gone is replaced.

    Each connecting process's user id is checked (SO_PEERCRED, or
    LOCAL_PEERCRED on macOS and BSD) and any other user is closed on
    without a reply. A Client gets ``HANDSHAKE_SECONDS`` to send Hello. A
    message that breaks the wire contract is answered with ``Exit`` and
    closes the connection. At most 64 connections are open at once.

    Raises FileExistsError if another core is serving at ``socket`` or
    something other than a socket of this user's is there, PermissionError
    if a directory fails the checks, ValueError if the path is relative or
    too long for a Unix socket, and OSError on a platform that can't check
    a peer's user id.
    """
    from kelpye.implementations.wire.server import serve as _serve

    return await _serve(core, socket)


async def connect(socket: Path) -> Core:
    """Connect to a core serving at ``socket``. Each ``attach``,
    ``attach_agent`` or ``visit`` opens one connection, which is one
    Session, one Agent Session or one Visit. Clients can't tell the result from an
    in-process core, except that ``Session.output`` can be iterated only
    once.

    Raises PermissionError unless ``socket`` and its directories pass the
    checks in ``serve``, the socket belongs to this user with no group or
    other permission bits, and, on each ``attach``, the process serving it
    belongs to this user. Raises FileNotFoundError if nothing is there.
    """
    from kelpye.implementations.wire.client import connect as _connect

    return await _connect(socket)
