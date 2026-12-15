"""Embeds: content that isn't Buffer text, drawn by the Client in a rectangle
the core assigns (CONTEXT.md, ADR 0010).

An Embed is created with ``Registrar.embed`` and then placed: over a whole
View with ``View.set_embed``, or in rows reserved between lines with a
``decoration.EmbedBlock``. Each View that shows it gets its own instance,
with its own page and state.

No Plugin code runs in the Client. An owner talks to its instances only
through the ``Embed`` handle and its ``EmbedHandler``.

A Terminal is the one kind the core draws itself, as ordinary lines of the
View's Frame, so it needs nothing from the Client.

Everything an instance sends is untrusted data, whatever the owner put in
it: a Page may be showing content from a file, a remote Host or an LLM.
Nothing an instance sends can run a Command, send keys, take focus or open a
Prompt by itself; only the handler's own code acts on it.

A Page's message or link is never the user's consent. Any script in the Page
can send a message or click a link, so a handler that needs the user's
decision asks for it outside the Page (a Prompt, or a Command the user runs).

Each instance's callbacks run one at a time, in the order its reports
arrived, so ``on_ready`` has returned before that instance's first
``on_message`` starts.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, NewType, Protocol

from kelpye.interfaces.hosts.host import PTY_MAX
from kelpye.interfaces.ui.keymap import Key, Mod
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.ui.client import CursorShape

EmbedId = NewType("EmbedId", str)

IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
"""The only image types an Image or a Screencast frame may use. A Client
that accepts Images accepts all three.
"""

MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_EMBED_BYTES = 64 * 1024 * 1024  # all of one Embed's assets together
MAX_OWNER_EMBED_BYTES = 256 * 1024 * 1024  # all of one owner's Embeds together
MAX_MESSAGE_JSON_BYTES = 1024 * 1024  # one message to or from a Page, encoded
MAX_IMAGE_PIXELS = 64 * 1024 * 1024
MAX_TERMINAL_STYLES = 4096  # distinct TermStyles in one TermScreen


class EmbedKind(StrEnum):
    IMAGE = "image"
    PAGE = "page"
    BROWSER = "browser"
    SCREENCAST = "screencast"
    TERMINAL = "terminal"


@dataclass(frozen=True, slots=True)
class Asset:
    """One file of an Embed. Raises ValueError if ``data`` is larger than
    ``MAX_ASSET_BYTES``.
    """

    data: bytes
    media_type: str


@dataclass(frozen=True, slots=True)
class Image:
    """A raster image, drawn by the Client without a web engine, scaled to
    fit its rectangle with its aspect ratio kept.

    The core decodes the image before accepting it. ``Registrar.embed`` and
    ``Embed.update`` raise ValueError if ``media_type`` isn't in
    ``IMAGE_TYPES``, the data doesn't decode as that type, or it has more
    than ``MAX_IMAGE_PIXELS`` pixels.
    """

    data: bytes
    media_type: str
    alt: str


@dataclass(frozen=True, slots=True)
class Page:
    """HTML and its assets, shown in a sandboxed web view (ADR 0010).

    ``files`` maps relative paths such as ``"index.html"`` or
    ``"js/plot.js"`` to Assets; ``entry`` is the one loaded first. A Page
    can load only its own files. Every instance has its own random origin
    and keeps nothing between loads. It has no network access and can't
    navigate, open windows, download, ask for permissions or show dialogs.

    - ``scripts``: run the Page's scripts. If the owner gave a
      ``PageHandler``, each instance then has a message channel to it:
      ``kelpye.post(message)`` and ``kelpye.onmessage`` in the Page,
      ``PageEmbed.post`` and ``PageHandler.on_message`` here. Without one,
      what the scripts send is dropped and ``post`` raises TypeError.
    - ``keys``: let the user enter Pass-through into this Page
      (``Keyboard.pass_through``).

    Never build ``files`` by writing untrusted data into HTML or script.
    Pass such data as a JSON Asset or as a message.

    Raises ValueError if ``entry`` isn't in ``files``, a path is absolute or
    contains ``..``, or the files together exceed ``MAX_EMBED_BYTES``.
    """

    files: Mapping[str, Asset]
    alt: str
    entry: str = "index.html"
    scripts: bool = False
    keys: bool = False


@dataclass(frozen=True, slots=True)
class Browser:
    """The live web, for the user's own browsing (ADR 0010).

    It uses the Client's persistent browsing profile and has no message
    channel: Plugins can't drive it. What it shows (address, title, text, a
    screenshot) can be read through ``PluginApi.read_embed``, which Agent
    Sessions use. Its traffic leaves from the Client's machine; reach a port on
    a remote Host through ``ClientContext.open_tunnel``.

    The core draws a title row on every View showing a Browser, with the
    address, whether the connection is secure, and the profile name. A
    Plugin can't change or hide that row.

    Downloads and permission requests (``client.BrowserAsk``) are answered
    by the user through the core's Prompt; Plugins don't see them. A page
    can't open a Prompt while the user is elsewhere: an ask is shown only
    while its View is active and no other prompt is, one at a time, with
    "deny" selected first, and accepting does nothing until one second
    after the prompt appears or its input or selection last changed. Until
    then the address row says how many requests are waiting. The question
    names the origin in punycode and only the file name's last component,
    never page text. An answer lasts for the Client process's life, per
    origin; asks a user refused aren't asked again for a minute.

    ``url`` is where a new instance starts. Raises ValueError unless its
    scheme is ``http`` or ``https``.
    """

    url: str
    alt: str


@dataclass(frozen=True, slots=True)
class Screencast:
    """A live picture of something running elsewhere, such as the Agent
    Browser. The owner supplies frames with ``ScreencastEmbed.push``; the Client shows
    the newest one, scaled to fit with its aspect ratio kept.

    While the user is in Pass-through into a Screencast, their keys, text
    and pointer input go to ``ScreencastHandler.on_input``. Otherwise it gets no
    input.
    """

    alt: str


@dataclass(frozen=True, slots=True)
class Terminal:
    """A character grid the owner keeps current with ``TerminalEmbed.show``,
    such as a terminal emulator's screen. The core draws it into the lines
    of each View showing it; it can only be placed over a whole View
    (``View.set_embed``), not in an ``EmbedBlock``.

    Input doesn't go to the Embed: keys reach the View's Key State Keymaps
    like any other key, so the owner binds them there.
    """

    alt: str


_HEX = re.compile(r"#[0-9a-f]{6}")

type TermColor = int | str | None
"""0..15: an ANSI colour, drawn with the face ``terminal.ansi-<n>`` so
themes apply; ``"#rrggbb"`` (lowercase): that exact colour; None: the
View's base face.
"""


@dataclass(frozen=True, slots=True)
class TermStyle:
    """How a run of cells is drawn. ``link`` marks a hyperlink, drawn with the
    face ``terminal.link`` over the rest. Raises ValueError for a colour
    outside ``TermColor``.
    """

    fg: TermColor = None
    bg: TermColor = None
    bold: bool = False
    italic: bool = False
    underline: bool = False
    reverse: bool = False
    link: bool = False

    def __post_init__(self) -> None:
        for c in (self.fg, self.bg):
            ok = (c is None or (type(c) is int and 0 <= c <= 15)
                  or (isinstance(c, str) and _HEX.fullmatch(c) is not None))
            if not ok:
                raise ValueError(f"not a terminal colour: {c!r}")


@dataclass(frozen=True, slots=True)
class TermSpan:
    """Text drawn in one style. Its width in cells is what ``cells`` gives."""

    text: str
    style: TermStyle = TermStyle()


type TermRow = tuple[TermSpan, ...]


@dataclass(frozen=True, slots=True)
class TermScreen:
    """One whole screen: ``rows`` top to bottom, each exactly ``cols`` cells
    wide. ``cursor`` is (row, col), or None when hidden. Raises ValueError
    unless ``cols`` and ``len(rows)`` are in 1..``hosts.PTY_MAX``.

    Rows are immutable, so a new screen shares its unchanged rows with the
    previous one; the core may rely on that to skip work.
    """

    cols: int
    rows: tuple[TermRow, ...]
    cursor: tuple[int, int] | None = None
    cursor_shape: CursorShape | None = None  # None: the View's usual shape

    def __post_init__(self) -> None:
        if not (1 <= self.cols <= PTY_MAX and 1 <= len(self.rows) <= PTY_MAX):
            raise ValueError(f"terminal screen {self.cols}x{len(self.rows)} isn't within 1..{PTY_MAX}")


type EmbedContent = Image | Page | Browser | Screencast | Terminal


@dataclass(frozen=True, slots=True)
class EmbedSnapshot:
    """What one Embed instance shows (``PluginApi.read_embed``). Fields that
    don't apply are None.

    - ``image``: an Image's data, a Screencast's newest frame, or a Browser
      screenshot.
    - ``page``: a Page's content as given.
    - ``browser`` and ``text``: a Browser's state and visible text.
    - ``text``: a Terminal's screen as text, one line per row, trailing
      blanks removed.
    """

    kind: EmbedKind
    owner: str
    alt: str
    image: Image | None = None
    page: Page | None = None
    browser: BrowserState | None = None
    text: str | None = None


@dataclass(frozen=True, slots=True)
class EmbedInstance:
    """One Embed shown in one View."""

    embed: EmbedId
    view: ViewId


class PointerKind(StrEnum):
    MOVE = "move"
    PRESS = "press"
    RELEASE = "release"
    WHEEL = "wheel"


@dataclass(frozen=True, slots=True)
class Pointer:
    """Pointer input over a Screencast during Pass-through.

    ``x`` and ``y`` are fractions of the picture's width and height, from
    its top-left corner, so they don't depend on how large it is drawn.
    ``button`` is 1 (left), 2 (middle), 3 (right) or 0. ``dx`` and ``dy``
    are wheel steps.
    """

    kind: PointerKind
    x: float
    y: float
    button: int = 0
    mods: Mod = Mod.NONE
    dx: float = 0.0
    dy: float = 0.0


type EmbedInput = Key | str | Pointer
"""A key, committed text from an input method, or pointer input."""


class BrowserAction(StrEnum):
    NAVIGATE = "navigate"
    BACK = "back"
    FORWARD = "forward"
    RELOAD = "reload"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class BrowserState:
    """What one Browser instance is showing, as reported by the Client."""

    url: str
    title: str
    secure: bool  # https with a valid certificate
    loading: bool
    can_go_back: bool
    can_go_forward: bool


class EmbedHandler:
    """Callbacks for one Embed's instances. Subclass the handler for the
    Embed's kind and override what you need; every method does nothing by
    default and may be sync or async.

    Callbacks run as the Embed's owner, outside the input loop. An exception
    is handled like one from an Event callback (ADR 0003).
    """

    def on_ready(self, instance: EmbedInstance) -> None | Awaitable[None]:
        """The instance is showing the Embed's current content. A Page with
        scripts can now receive messages. Called again after ``Embed.update``
        reloads it.
        """

    def on_gone(self, instance: EmbedInstance, reason: str) -> None | Awaitable[None]:
        """The instance no longer exists: its View closed, the Embed was
        removed from it or closed, the Client detached, or its web view
        crashed or broke a limit (``client.EmbedGone``). Called once for
        every instance, whether or not it was ever ready, so an instance
        that fails while loading is reported too and ``instance`` may be
        one ``on_ready`` never named. Nothing is called for it afterwards.
        """


class PageHandler(EmbedHandler):
    def on_message(self, instance: EmbedInstance, message: Any) -> None | Awaitable[None]:
        """A Page's script called ``kelpye.post(message)``. ``message`` is
        decoded JSON and is untrusted. The core drops messages over
        ``MAX_MESSAGE_JSON_BYTES``, and delivers at most
        ``core_settings.EMBEDS_MESSAGE_RATE`` messages a second to one
        owner's handlers, dropping the rest.
        """

    def on_link(self, instance: EmbedInstance, url: str) -> None | Awaitable[None]:
        """The user clicked a link in a Page. The Page didn't navigate. A
        navigation started by script isn't reported.
        """


class ScreencastHandler(EmbedHandler):
    def on_input(self, instance: EmbedInstance, input: EmbedInput) -> None | Awaitable[None]:
        """Input during Pass-through. Pointer moves are latest-wins: if
        several are waiting, only the newest is delivered.
        """


class TerminalHandler(EmbedHandler):
    def on_resize(self, cols: int, rows: int) -> None | Awaitable[None]:
        """The size the Terminal should be: the text area of the most
        recently focused View showing it. Called when it is first shown and
        whenever that size or View changes, at most once per
        ``TERMINAL_RESIZE_DELAY`` seconds (the newest size wins). Other
        Views showing it clip or pad the screen.
        """


TERMINAL_RESIZE_DELAY = 0.05


class BrowserHandler(EmbedHandler):
    def on_navigated(self, instance: EmbedInstance, state: BrowserState) -> None | Awaitable[None]:
        """A Browser instance's state changed."""


class Embed[C: EmbedContent](Protocol):
    """The owner's handle on one Embed. It is closed when its owner goes
    away (see ``Registrar``). An Image needs nothing more than this; the
    other kinds add their own methods below.
    """

    @property
    def id(self) -> EmbedId: ...

    @property
    def owner(self) -> str: ...

    @property
    def content(self) -> C: ...

    def update(self, content: C) -> None:
        """Replace the content in every instance. An Image is redrawn. A
        Page is reloaded, losing its script state: its instances stop being
        ready until ``on_ready`` is called again. A Browser navigates to
        the new ``url``.

        Raises ValueError for the reasons the content's type gives.
        """
        ...

    def instances(self) -> Sequence[EmbedInstance]:
        """Instances that are ready, across all Clients."""
        ...

    def close(self) -> None:
        """Remove the Embed from every View and Decoration Layer and end its
        instances. Calling it twice does nothing.
        """
        ...


class PageEmbed(Embed[Page], Protocol):
    def post(self, message: Any, *, to: EmbedInstance | None = None) -> None:
        """Send a JSON-serializable message to the Page's script in one
        instance, or in every ready instance when ``to`` is None. An
        instance that isn't ready doesn't receive it; wait for ``on_ready``.
        It reaches ``kelpye.onmessage`` once the script has set it.

        Raises ValueError if the encoded message is larger than
        ``MAX_MESSAGE_JSON_BYTES``, TypeError unless the Page has ``scripts``.
        """
        ...


class ScreencastEmbed(Embed[Screencast], Protocol):
    def push(self, frame: bytes, media_type: str = "image/jpeg") -> None:
        """Show a new frame in every instance. Frames are latest-wins: a
        slow Client skips to the newest. Raises ValueError for a type
        outside ``IMAGE_TYPES``.
        """
        ...


class BrowserEmbed(Embed[Browser], Protocol):
    def browse(self, action: BrowserAction, url: str | None = None, *, to: EmbedInstance | None = None) -> None:
        """Act on one instance, or on every instance when ``to`` is None.
        ``url`` is required for NAVIGATE and must be ``http`` or ``https``
        (ValueError otherwise).
        """
        ...

    def state(self, instance: EmbedInstance) -> BrowserState | None:
        """The instance's latest reported state, or None before the first report."""
        ...


class TerminalEmbed(Embed[Terminal], Protocol):
    def show(self, screen: TermScreen) -> None:
        """Show ``screen`` in every View showing the Terminal. Latest-wins:
        only the newest screen is kept, and a slow Client skips to it.

        The core keeps columns aligned whatever the text: a cell it would
        show in caret or ``<U+...>`` notation, or whose width disagrees with
        the row's, is drawn as U+FFFD padded to its width. Styles past
        ``MAX_TERMINAL_STYLES`` are drawn with the base face.

        Raises ValueError if a row isn't ``screen.cols`` cells wide or the
        cursor is outside the screen.
        """
        ...
