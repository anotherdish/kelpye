"""Embeds: content that isn't Buffer text, drawn by the Client in a rectangle
the core assigns (CONTEXT.md, ADR 0010).

An Embed is created with ``Registrar.embed`` and then placed: over a whole
View with ``View.set_embed``, or in rows reserved between lines with a
``decoration.EmbedBlock``. Each View that shows it gets its own instance,
with its own page and state.

No Plugin code runs in the Client. An owner talks to its instances only
through the ``Embed`` handle and its ``EmbedHandler``.

Everything an instance sends is untrusted data, whatever the owner put in
it: a Page may be showing content from a file, a remote Host or an LLM.
Nothing an instance sends can run a Command, send keys, take focus or open a
Prompt by itself; only the handler's own code acts on it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, NewType, Protocol

from pye.interfaces.ui.keymap import Key, Mod
from pye.interfaces.ui.view import ViewId

EmbedId = NewType("EmbedId", str)

IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
"""The only image types an Image or a Screencast frame may use. A Client
that accepts Images accepts all three.
"""

MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_EMBED_BYTES = 64 * 1024 * 1024  # all of one Embed's assets together
MAX_MESSAGE_JSON_BYTES = 1024 * 1024  # one message to or from a Page, encoded
MAX_IMAGE_PIXELS = 64 * 1024 * 1024


class EmbedKind(StrEnum):
    IMAGE = "image"
    PAGE = "page"
    BROWSER = "browser"
    SCREENCAST = "screencast"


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

    - ``scripts``: run the Page's scripts. Each instance then has a message
      channel to the owner: ``pye.post(message)`` and ``pye.onmessage`` in
      the Page, ``Embed.post`` and ``EmbedHandler.on_message`` here.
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
    channel. Its traffic leaves from the Client's machine; reach a port on
    a remote Host through ``ClientContext.open_tunnel``.

    The core draws a title row on every View showing a Browser, with the
    address, whether the connection is secure, and the profile name. A
    Plugin can't change or hide that row.

    Downloads and permission requests are answered by the user through the
    core's Prompt; Plugins don't see them.

    ``url`` is where a new instance starts. Raises ValueError unless its
    scheme is ``http`` or ``https``. A labelled owner can't create a
    Browser (``Registrar.embed`` raises PermissionError).
    """

    url: str
    alt: str


@dataclass(frozen=True, slots=True)
class Screencast:
    """A live picture of something running elsewhere, such as the Agent
    Browser. The owner supplies frames with ``Embed.push``; the Client shows
    the newest one, scaled to fit with its aspect ratio kept.

    While the user is in Pass-through into a Screencast, their keys, text
    and pointer input go to ``EmbedHandler.on_input``. Otherwise it gets no
    input.
    """

    alt: str


type EmbedContent = Image | Page | Browser | Screencast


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
    """Callbacks for one Embed's instances. Subclass it and override what
    you need; every method does nothing by default and may be sync or async.

    Callbacks run as the Embed's owner, outside the input loop. An exception
    is handled like one from an Event callback (ADR 0003).
    """

    def on_ready(self, instance: EmbedInstance) -> None | Awaitable[None]:
        """The instance is showing its content. A Page with scripts can now
        receive messages. Called again after ``Embed.update`` reloads it.
        """

    def on_message(self, instance: EmbedInstance, message: Any) -> None | Awaitable[None]:
        """A Page's script called ``pye.post(message)``. ``message`` is
        decoded JSON and is untrusted. The core drops messages over
        ``MAX_MESSAGE_JSON_BYTES`` and limits their rate.
        """

    def on_link(self, instance: EmbedInstance, url: str) -> None | Awaitable[None]:
        """The user clicked a link in a Page. The Page didn't navigate."""

    def on_input(self, instance: EmbedInstance, input: EmbedInput) -> None | Awaitable[None]:
        """Input for a Screencast during Pass-through. Pointer moves are
        latest-wins: if several are waiting, only the newest is delivered.
        """

    def on_navigated(self, instance: EmbedInstance, state: BrowserState) -> None | Awaitable[None]:
        """A Browser instance's state changed."""

    def on_gone(self, instance: EmbedInstance, reason: str) -> None | Awaitable[None]:
        """The instance no longer exists: its View closed, the Embed was
        removed from it or closed, the Client detached, or its web view
        crashed or broke a limit.
        """


class Embed(Protocol):
    """The owner's handle on one Embed. It is closed when its owner goes
    away (see ``Registrar``).

    Methods that don't apply to the Embed's kind raise TypeError.
    """

    @property
    def id(self) -> EmbedId: ...

    @property
    def owner(self) -> str: ...

    @property
    def content(self) -> EmbedContent: ...

    def update(self, content: EmbedContent) -> None:
        """Replace the content in every instance. An Image is redrawn. A
        Page is reloaded, losing its script state, and ``on_ready`` is
        called again. A Browser navigates to the new ``url``.

        Raises ValueError if ``content`` is of a different kind, or for the
        reasons its type gives.
        """
        ...

    def instances(self) -> Sequence[EmbedInstance]:
        """Instances that are ready, across all Clients."""
        ...

    def post(self, message: Any, *, to: EmbedInstance | None = None) -> None:
        """Send a JSON-serializable message to a Page's script, or to every
        ready instance when ``to`` is None. An instance that isn't ready
        doesn't receive it; wait for ``on_ready``.

        Raises ValueError if the encoded message is larger than
        ``MAX_MESSAGE_JSON_BYTES``, TypeError unless this is a Page with
        ``scripts``.
        """
        ...

    def push(self, frame: bytes, media_type: str = "image/jpeg") -> None:
        """Show a new Screencast frame in every instance. Frames are
        latest-wins: a slow Client skips to the newest. Raises ValueError
        for a type outside ``IMAGE_TYPES``.
        """
        ...

    def browse(self, action: BrowserAction, url: str | None = None, *, to: EmbedInstance | None = None) -> None:
        """Act on a Browser instance, or on every instance when ``to`` is
        None. ``url`` is required for NAVIGATE and must be ``http`` or
        ``https`` (ValueError otherwise).
        """
        ...

    def state(self, instance: EmbedInstance) -> BrowserState | None:
        """A Browser instance's latest reported state, or None before the first report."""
        ...

    def close(self) -> None:
        """Remove the Embed from every View and Decoration Layer and end its
        instances. Calling it twice does nothing.
        """
        ...
