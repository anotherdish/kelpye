"""The Client contract, as core-side types (ADR 0001, ADR 0010).

``proto/pye/v1/editor.proto`` is the wire form of these types. The two are
converted only at the transport boundary. Clients such as the desktop Client
are launchers that attach through ``Core``; they aren't Plugins.

Input loop:

- Inputs (``ClientInput``) are handled one at a time, in order. The loop
  waits for each command, except that a command waiting on Prompt or
  Keyboard lets later inputs through to the prompt or capture.
- C-g cancels the running command's task.
- ``Frame.last_input_seq`` means every input up to and including that
  sequence number has been fully handled.
- A ``Mouse`` is turned into a mouse key (see ``keymap.KeyChord``) and
  dispatched like a key, through captures and then the Keymaps of the View
  under the pointer. The core works out what was hit; Clients send only
  Cells. Drags are latest-wins: if several are waiting, only the newest is
  handled. A Mouse outside the window is dropped.
- A ``TextInput`` runs the command named by ``core_settings.TEXT_INPUT_COMMAND``
  with ``text=``. A ``CloseRequested`` runs ``core_settings.CLOSE_COMMAND``.
- A ``WindowFocus`` publishes ``WindowFocusChanged``.

Reports (``ClientReport``) are about Embeds, Tunnels and the clipboard. They
aren't numbered and are handled outside the input loop, so a busy command
never holds up a Page's messages or an asset download. A Client writes its
inputs ahead of any reports it has waiting, so a Page that floods its
channel can't delay a key.

Keys always come to the core first. During Pass-through
(``Frame.pass_through``) the Client checks each key against the escape
chords and sends a match to the core as a ``Key``; every other key goes to
the Embed. Pointer input over a Page or a Browser goes to its web view, and
a press is also sent as a ``Mouse`` so the core can focus the View.

Text safety. Text can come from untrusted files, file names, web pages and
remote hosts, so every string in every ``ServerOutput`` is made safe once,
where it leaves the core (``Session.output``), for both transports:

- C0 controls, DEL and C1 controls become caret notation such as ``^[``
  (the core has already expanded tabs).
- Lone surrogates become U+FFFD.
- Bidirectional-override and zero-width characters are shown visibly, as
  ``<U+202E>``, so text can't be displayed differently from what it is.

The exceptions are delivered unchanged: ``Clipboard.text``, capped at
``MAX_CLIPBOARD_BYTES``; asset, Screencast and Tunnel bytes; and
``EmbedPost.json``, which only a Page's script reads.

The core keeps every message under ``MAX_MESSAGE_BYTES``: it truncates run
text, and sends assets in chunks of at most ``CHUNK_BYTES``. A Client must
do the same with what it sends.

Neither side takes the other's word for a limit. The core checks every
report against the limits here and in ``embed``, and a Client checks
everything the core sends, because a core may one day run on another
machine.

The core computes all geometry. Positions and sizes are in Cells of the
Client's base font, with wide characters taking two, and are absolute
window coordinates unless stated otherwise.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NewType, Protocol

from pye.interfaces.ui.embed import BrowserAction, BrowserState, EmbedId, EmbedInput, EmbedKind
from pye.interfaces.ui.keymap import Key, KeyChord, Mod
from pye.interfaces.ui.view import ViewId

PROTOCOL_VERSION = 2
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_CLIPBOARD_BYTES = 1024 * 1024
CHUNK_BYTES = 256 * 1024
"""The most asset or Tunnel bytes in one message."""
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


@dataclass(frozen=True, slots=True)
class Resize:
    """Sent when the window, the font metrics or the scale change. Applying
    a new ``Frame.font`` normally leads to one.
    """

    width: int
    height: int
    cell_width: float
    cell_height: float
    scale: float = 1.0


@dataclass(frozen=True, slots=True)
class TextInput:
    """Text committed by an input method, which isn't a single key press."""

    text: str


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
    """

    kind: MouseKind
    row: int
    col: int
    button: int = 0
    mods: Mod = Mod.NONE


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
    """The Client ended an instance by itself. The core shows the text
    alternative there and stops placing it. The reasons:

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
    """A Page's script called ``pye.post``. ``json`` is the encoded message."""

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
    as the camera. The Client waits for a ``BrowserAnswer`` and refuses if
    none comes. ``detail`` is the file name or the permission's name.
    """

    request: int
    embed: EmbedId
    view: ViewId
    kind: BrowserAskKind
    origin: str
    detail: str


@dataclass(frozen=True, slots=True)
class TunnelListening:
    """The answer to a ``TunnelListen``. ``port`` is the loopback port the
    Client is listening on, or None if it couldn't listen.
    """

    tunnel: TunnelId
    port: int | None


@dataclass(frozen=True, slots=True)
class TunnelConnected:
    """A local program connected to the Tunnel's port. ``conn`` numbers the
    connection within the Tunnel.
    """

    tunnel: TunnelId
    conn: int


@dataclass(frozen=True, slots=True)
class TunnelData:
    """Bytes for one Tunnel connection, in either direction, at most
    ``CHUNK_BYTES``. Each side stops reading its socket while its outgoing
    queue is full, so a fast sender can't grow memory without limit.
    """

    tunnel: TunnelId
    conn: int
    data: bytes


@dataclass(frozen=True, slots=True)
class TunnelClosed:
    """One Tunnel connection ended, in either direction."""

    tunnel: TunnelId
    conn: int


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
    | TunnelClosed
)


# --- core → client: Frames ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResolvedStyle:
    """A concrete style, with every face already applied. Colours are
    ``"#rrggbb"``. The core has already swapped them for a reversed face.
    """

    fg: str
    bg: str
    bold: bool = False
    italic: bool = False
    underline: bool = False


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
    """One visible line of text, drawn at ``row`` within the View's area.
    Rows between Lines are reserved for Embeds. ``runs`` cover only the
    visible columns; Selections, secondary cursors and Virtual Text are
    already applied. ``gutter`` is padded by the core to exactly the View's
    ``gutter_width`` cells.
    """

    row: int
    number: int  # Buffer line index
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
class ViewFrame:
    """Everything needed to draw one View. Fill ``area`` with
    ``Frame.styles[base]``, then draw each Line at its row: its gutter in
    the first ``gutter_width`` cells and its runs after them, clipped to
    ``area``. Then draw ``embeds``. The mode line, if there is one, is the
    last row of ``area``.
    """

    view: ViewId
    area: Rect
    base: int
    lines: tuple[Line, ...]  # top to bottom
    gutter_width: int = 0
    mode_line: tuple[Run, ...] | None = None
    embeds: tuple[EmbedPlacement, ...] = ()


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

    Draw order: ``views``, ``bars``, ``floats`` (in order), ``echo``. A
    Floating View is drawn above every Embed beneath it.

    - ``views`` holds only Views that are showing; a View behind another
      tab is left out.

    - ``styles`` is this Frame's style table; index 0 is the default style.
    - ``echo`` is the Echo Area: the active Prompt's View, or the latest
      message. Candidate lists are ordinary Views drawn by a Plugin.
    - ``active`` is the View that has focus. It may be in ``views``,
      ``floats`` or ``echo``.
    - ``cursor`` is None when the cursor is hidden or off screen.
    - An Embed named in a placement has been opened by an earlier
      ``EmbedOpen``.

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
    bars: tuple[Bar, ...] = ()
    floats: tuple[ViewFrame, ...] = ()  # hidden floats are left out
    cursor: Cursor | None = None
    pass_through: PassThrough | None = None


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

    ``label`` is set for an Embed from a labelled owner. The core draws the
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
    """Deliver ``json`` to ``pye.onmessage`` in one Page instance, in the
    order sent. Sent only after that instance's ``EmbedReady``. If the
    script hasn't set ``pye.onmessage`` yet, the Client holds the message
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
    """The user's answer to a ``BrowserAsk``."""

    request: int
    allow: bool


@dataclass(frozen=True, slots=True)
class TunnelListen:
    """Listen on a loopback port for a new Tunnel; answered by ``TunnelListening``."""

    tunnel: TunnelId


@dataclass(frozen=True, slots=True)
class TunnelStop:
    """Stop listening and close the Tunnel's connections."""

    tunnel: TunnelId


@dataclass(frozen=True, slots=True)
class Exit:
    reason: str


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
    | TunnelClosed
    | TunnelStop
    | Exit
)
"""The core writes these from two queues, each in the order it was filled.

- The main queue holds everything but bulk data. Queuing a Frame removes
  any Frame still waiting in it, so a Client gets only the newest Frame and
  never one older than a message already written.
- The bulk queue holds ``AssetChunk``, ``AssetError``, ``ScreencastFrame``,
  ``TunnelData`` and ``TunnelClosed``. Queuing a ``ScreencastFrame``
  removes one still waiting for the same Embed.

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
    but always gets the newest one eventually. No other output is dropped.
    """

    @property
    def id(self) -> ClientId: ...

    async def send(self, input: ClientInput) -> int:
        """Queue an input and return its sequence number."""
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
        """
        ...

    async def close(self) -> None:
        """Detach this Client. Every View in its Layout closes, each
        publishing ``ViewClosed``, and so do its Embed instances and
        Tunnels. Buffers stay open.
        """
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
