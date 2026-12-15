"""Embeds, core side (ui/embed.py, ui/client.py, ADR 0010).

Handles: ``EmbedImpl`` for Images, and ``PageEmbedImpl``,
``ScreencastEmbedImpl``, ``BrowserEmbedImpl`` and ``TerminalEmbedImpl`` for
the kinds with their own methods. Content is validated on ``create`` and
``update``; Image data is checked structurally (type, header, dimensions)
and never decoded in the core, since decoding untrusted images belongs to
the Client.

A Terminal is drawn by the core (frame.py), so it never reaches a Client:
its instances exist only in the core, ready as soon as they are placed,
with no ``EmbedOpen``/``EmbedClose`` and no reports. ``show`` checks and
converts each new row once (``TermLine``), keyed by the row's identity, so
rows a screen shares with the previous one cost nothing.

Lifecycle, per Client (``sync``, run before every Frame is built):

- An Embed is *placed* in a View when it is the View's Embed or an
  EmbedBlock in a layer drawn there, wherever the View is scrolled and
  even behind a tab. Each placed (Embed, View) pair is one instance.
- Not every placement gets an instance: not a kind the Client can't draw
  (``Hello.embeds``), not one the Client reported gone, and not a Page or
  Browser past ``embeds.max_web_views``. Those show their text alternative.
- ``EmbedOpen`` is queued before the Frame for an Embed placed for the
  first time, or whose revision changed (``update``). ``EmbedClose`` for
  one View when an instance's placement goes away, and for every View
  (forgetting the Embed) when nothing places it in the Client any more.

Reports are checked before anything else: an Embed, View or instance this
Client doesn't have is dropped, as is an ``EmbedReady`` for another
revision, a Page message over ``MAX_MESSAGE_JSON_BYTES``, past the owner's
``embeds.message_rate``, or from an instance that isn't ready, and input
for an instance the user isn't in Pass-through with.

Handlers run as the Embed's owner, outside the input loop, one callback at
a time per instance, in the order the reports arrived. ``on_gone`` is
called once for every instance, ready or not, and nothing after it, so an
instance that fails while loading is reported too.

Assets are served by hash in ``CHUNK_BYTES`` chunks through the Session's
bulk queue, only for the current revision of an Embed opened for that
Client.

A ``BrowserAsk`` for an instance this Client has goes to
``core.browser_asks`` (browser_asks.py), which ``sync`` also lets show the
next waiting ask. Tunnel reports go to ``core.tunnels`` from the Session.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import math
import re
import struct
import time
import zlib
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from kelpye.implementations.core.owners import Owner
from kelpye.implementations.textsafe import joins_emoji, render_char, sanitize
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import DEFAULT, USER
from kelpye.interfaces.ui.client import (
    MAX_CAPTURE_IMAGE_BYTES,
    MAX_CAPTURE_TEXT_BYTES,
    MAX_MESSAGE_BYTES,
    AssetError,
    AssetRef,
    AssetRequest,
    BrowserAsk,
    BrowserCommand,
    BrowserReport,
    ClientReport,
    EmbedClose,
    EmbedGone,
    EmbedInputReport,
    EmbedLink,
    EmbedMessage,
    EmbedOpen,
    EmbedPost,
    EmbedReady,
    OpenBrowser,
    OpenImage,
    OpenPage,
    OpenScreencast,
    ScreencastFrame,
)
from kelpye.interfaces.ui.cells import graphemes
from kelpye.interfaces.ui.client import CursorShape
from kelpye.interfaces.ui.embed import (
    IMAGE_TYPES,
    MAX_EMBED_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_MESSAGE_JSON_BYTES,
    MAX_OWNER_EMBED_BYTES,
    MAX_TERMINAL_STYLES,
    TERMINAL_RESIZE_DELAY,
    Browser,
    BrowserAction,
    BrowserState,
    EmbedId,
    EmbedInstance,
    EmbedKind,
    EmbedSnapshot,
    Image,
    Page,
    Pointer,
    PointerKind,
    Screencast,
    Terminal,
    TermRow,
    TermScreen,
    TermSpan,
    TermStyle,
)
from kelpye.interfaces.ui.keymap import Key
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.embeds")

_ids = count(1)
GLOBAL = (USER, DEFAULT)
MAX_ALT_CHARS = 4096
"""``alt`` is cut to this in ``EmbedOpen``, which must fit in one message."""
MAX_REPORT_TEXT = 8192
"""The longest URL, title, reason or input text taken from a report."""
MAX_SCREENCAST_FRAME = MAX_MESSAGE_BYTES - 64 * 1024
"""A Screencast frame travels in one message."""
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


# --- validation -------------------------------------------------------------------------


def _image_size(data: bytes, media_type: str) -> tuple[int, int]:
    """Width and height from the header, or ValueError."""
    if media_type == "image/png":
        if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
            raise ValueError("not a PNG image")
        (length,) = struct.unpack(">I", data[8:12])
        chunk = data[12 : 16 + length]
        (crc,) = struct.unpack(">I", data[16 + length : 20 + length])
        if length != 13 or zlib.crc32(chunk) != crc:
            raise ValueError("a PNG image with a bad header")
        return struct.unpack(">II", data[16:24])  # type: ignore[return-value]
    if media_type == "image/jpeg":
        if data[:2] != b"\xff\xd8":
            raise ValueError("not a JPEG image")
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                raise ValueError("a JPEG image with a bad marker")
            marker = data[i + 1]
            (length,) = struct.unpack(">H", data[i + 2 : i + 4])
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return w, h
            i += 2 + length
        raise ValueError("a JPEG image without a frame header")
    if media_type == "image/webp":
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP" or len(data) < 30:
            raise ValueError("not a WebP image")
        kind = data[12:16]
        if kind == b"VP8X":
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return w, h
        if kind == b"VP8L":
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if kind == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF
        raise ValueError("an unknown WebP image")
    raise ValueError(f"unsupported image type {media_type!r}")


def _check_image(data: bytes, media_type: str) -> None:
    if media_type not in IMAGE_TYPES:
        raise ValueError(f"unsupported image type {media_type!r}")
    w, h = _image_size(data, media_type)
    if w < 1 or h < 1 or w * h > MAX_IMAGE_PIXELS:
        raise ValueError("an image with no pixels or too many")


def _http(url: Any) -> bool:
    return isinstance(url, str) and urlsplit(url).scheme in ("http", "https")


def validate(content: Any) -> int:
    """Check ``content``; returns its size in bytes for the owner's budget."""
    if isinstance(content, Image):
        _check_image(content.data, content.media_type)
        return len(content.data)
    if isinstance(content, Page):
        if content.entry not in content.files:
            raise ValueError(f"entry {content.entry!r} isn't in files")
        for path in content.files:
            if not isinstance(path, str) or not path or path.startswith("/") or ".." in path.split("/"):
                raise ValueError(f"bad Page path {path!r}")
        size = sum(len(a.data) for a in content.files.values())
        if size > MAX_EMBED_BYTES:
            raise ValueError("a Page larger than MAX_EMBED_BYTES")
        return size
    if isinstance(content, Browser):
        if not _http(content.url):
            raise ValueError("a Browser url must be http or https")
        return 0
    if isinstance(content, (Screencast, Terminal)):
        return 0
    raise TypeError(f"not Embed content: {type(content).__name__}")


def _kind(content: Any) -> EmbedKind:
    if isinstance(content, Image):
        return EmbedKind.IMAGE
    if isinstance(content, Page):
        return EmbedKind.PAGE
    if isinstance(content, Browser):
        return EmbedKind.BROWSER
    if isinstance(content, Terminal):
        return EmbedKind.TERMINAL
    return EmbedKind.SCREENCAST


# --- handles --------------------------------------------------------------------------


class EmbedImpl:
    """Implements ``Embed`` (an Image's handle, and the base of the others)."""

    def __init__(self, registry: EmbedRegistry, owner: Owner, content: Any, handler: Any, size: int) -> None:
        self._registry = registry
        self._id = EmbedId(f"e{next(_ids)}")
        self.owner_ = owner
        self.handler = handler
        self.revision = 0
        self.closed = False
        self.untrack: Callable[[], None] = lambda: None
        self.assets: dict[str, bytes] = {}
        self.open_content: Any = None
        self._set(content, size)

    def _set(self, content: Any, size: int) -> None:
        self._content, self.size = content, size
        self.revision += 1
        self.assets, refs = {}, []
        if isinstance(content, Image):
            ref = self._asset("image", content.data, content.media_type)
            self.open_content = OpenImage(ref)
        elif isinstance(content, Page):
            refs = [self._asset(path, a.data, a.media_type) for path, a in content.files.items()]
            self.open_content = OpenPage(content.entry, tuple(refs), content.scripts)
        elif isinstance(content, Browser):
            self.open_content = OpenBrowser(content.url)
        elif isinstance(content, Terminal):
            self.open_content = None  # drawn by the core, never opened in a Client
        else:
            self.open_content = OpenScreencast()

    def _asset(self, path: str, data: bytes, media_type: str) -> AssetRef:
        sha = hashlib.sha256(data).hexdigest()
        self.assets[sha] = data
        return AssetRef(path, sha, len(data), media_type)

    @property
    def id(self) -> EmbedId:
        return self._id

    @property
    def owner(self) -> str:
        return self.owner_.name

    @property
    def content(self) -> Any:
        return self._content

    @property
    def kind(self) -> EmbedKind:
        return _kind(self._content)

    @property
    def alt(self) -> str:
        return self._content.alt  # type: ignore[no-any-return]

    def update(self, content: Any) -> None:
        if self.closed:
            raise ValueError("the Embed is closed")
        if type(content) is not type(self._content):
            raise ValueError("update needs content of the same kind")
        size = validate(content)
        self._registry.check_budget(self.owner_, size - self.size)
        self._set(content, size)
        self._registry.updated(self)

    def instances(self) -> Sequence[EmbedInstance]:
        return self._registry.ready_instances(self)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.untrack()
        self._registry.closed(self)


class PageEmbedImpl(EmbedImpl):
    """Implements ``PageEmbed``."""

    def post(self, message: Any, *, to: EmbedInstance | None = None) -> None:
        if not self._content.scripts:
            raise TypeError("this Page has no scripts, so no message channel")
        if self.handler is None:
            raise TypeError("this Page has no PageHandler, so no message channel")
        encoded = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(encoded.encode("utf-8", "surrogatepass")) > MAX_MESSAGE_JSON_BYTES:
            raise ValueError("the message is larger than MAX_MESSAGE_JSON_BYTES")
        self._registry.post(self, encoded, to)


class ScreencastEmbedImpl(EmbedImpl):
    """Implements ``ScreencastEmbed``."""

    latest: ScreencastFrame | None = None

    def push(self, frame: bytes | bytearray, media_type: str = "image/jpeg") -> None:
        if not isinstance(frame, (bytes, bytearray)):
            raise TypeError("a Screencast frame is bytes")
        if len(frame) > MAX_SCREENCAST_FRAME:
            raise ValueError("a Screencast frame larger than one message")
        _check_image(bytes(frame), media_type)
        if self.closed:
            return
        self.latest = ScreencastFrame(self.id, bytes(frame), media_type)
        self._registry.pushed(self)


class BrowserEmbedImpl(EmbedImpl):
    """Implements ``BrowserEmbed``."""

    def browse(self, action: BrowserAction, url: str | None = None, *, to: EmbedInstance | None = None) -> None:
        action = BrowserAction(action)
        if action is BrowserAction.NAVIGATE:
            if not _http(url):
                raise ValueError("NAVIGATE needs an http or https url")
        self._registry.browse(self, action, url or "", to)

    def state(self, instance: EmbedInstance) -> BrowserState | None:
        inst = self._registry.instance(instance)
        return inst.browser if inst is not None and inst.embed is self else None


MAX_CLUSTER_CHARS = 32
"""A grapheme cluster longer than this (stacked combining marks) is drawn
as U+FFFD, so untrusted output can't make one Cell arbitrarily costly.
"""
_REPLACEMENT = "�"


@dataclass(frozen=True, slots=True)
class TermLine:
    """One TermRow made safe to draw: ``spans`` keep the row's Cells exactly
    (unsafe clusters became U+FFFD padded to their width), ``text`` is
    what ``read_embed`` gives for it.
    """

    spans: tuple[tuple[str, TermStyle], ...]
    text: str
    styles: tuple[TermStyle, ...]  # its distinct styles, in order


def _unsafe_cluster(cluster: str) -> bool:
    if len(cluster) > MAX_CLUSTER_CHARS:
        return True
    return any(render_char(ch)[1] and not joins_emoji(cluster, i) for i, ch in enumerate(cluster))


def _term_line(row: TermRow, cols: int) -> TermLine:
    """Check that ``row`` is ``cols`` Cells wide and convert it."""
    if not isinstance(row, tuple):
        raise TypeError("a TermRow is a tuple of TermSpans")
    spans: list[tuple[str, TermStyle]] = []
    width = 0
    for span in row:
        if not isinstance(span, TermSpan) or not isinstance(span.text, str) or not isinstance(span.style, TermStyle):
            raise TypeError("a TermRow is a tuple of TermSpans")
        text = span.text
        if text.isascii() and text.isprintable():
            width += len(text)
        else:
            parts: list[str] = []
            for cluster, w in graphemes(text):
                parts.append(_REPLACEMENT + " " * (w - 1) if _unsafe_cluster(cluster) else cluster)
                width += w
            text = "".join(parts)
        if width > cols:
            break
        if text:
            spans.append((text, span.style))
    if width != cols:
        raise ValueError(f"a terminal row isn't {cols} cells wide")
    styles = tuple(dict.fromkeys(style for _, style in spans))
    return TermLine(tuple(spans), "".join(t for t, _ in spans).rstrip(" "), styles)


class TerminalEmbedImpl(EmbedImpl):
    """Implements ``TerminalEmbed``. ``lines`` are the current screen's
    rows, converted; ``styles`` are the TermStyles drawn as given (the
    first ``MAX_TERMINAL_STYLES``), the rest use the base face.
    """

    screen: TermScreen | None = None
    lines: tuple[TermLine, ...] = ()
    styles: frozenset[TermStyle] = frozenset()
    _target: tuple[ViewId, int, int] | None = None  # the size on_resize should report
    _reported: tuple[ViewId, int, int] | None = None
    _timer: asyncio.TimerHandle | None = None
    _delivering = False

    def __init__(self, registry: EmbedRegistry, owner: Owner, content: Any, handler: Any, size: int) -> None:
        super().__init__(registry, owner, content, handler, size)
        self._by_row: dict[int, tuple[TermRow, TermLine]] = {}  # id(row): (row, its line), for the current screen

    def show(self, screen: TermScreen) -> None:
        if not isinstance(screen, TermScreen):
            raise TypeError("show takes a TermScreen")
        rows, cols = screen.rows, screen.cols
        if screen.cursor is not None:
            r, c = screen.cursor
            if not all(type(x) is int for x in (r, c)) or not (0 <= r < len(rows) and 0 <= c < cols):
                raise ValueError(f"the cursor {screen.cursor} is outside the {cols}x{len(rows)} screen")
        if screen.cursor_shape is not None and not isinstance(screen.cursor_shape, CursorShape):
            raise TypeError("cursor_shape is a CursorShape or None")
        old = self._by_row if self.screen is not None and self.screen.cols == cols else {}
        by_row: dict[int, tuple[TermRow, TermLine]] = {}
        lines: list[TermLine] = []
        converted = 0
        with self._registry.core.tracer.span("embed.terminal-show") as span:
            for row in rows:
                key = id(row)
                hit = by_row.get(key) or old.get(key)
                if hit is None or hit[0] is not row:
                    hit = (row, _term_line(row, cols))
                    converted += 1
                by_row[key] = hit
                lines.append(hit[1])
            styles: dict[TermStyle, None] = {}
            for line in lines:
                for style in line.styles:
                    if len(styles) >= MAX_TERMINAL_STYLES:
                        break
                    styles.setdefault(style)
            span.set_core("kelpye.rows", len(rows))
            span.set_core("kelpye.converted", converted)
        if self.closed:
            return
        self.screen, self.lines, self.styles, self._by_row = screen, tuple(lines), frozenset(styles), by_row
        self._registry.shown_screen(self)

    def text(self) -> str | None:
        """The screen as ``read_embed`` gives it."""
        return "\n".join(line.text for line in self.lines) if self.screen is not None else None

    # --- on_resize --------------------------------------------------------------------------

    def want_size(self, view: ViewId, cols: int, rows: int) -> None:
        """The size ``on_resize`` should report now; reported once it has
        held for ``TERMINAL_RESIZE_DELAY`` (the newest wins).
        """
        target = (view, cols, rows)
        if target == self._target or self.closed or not hasattr(self.handler, "on_resize"):
            return
        self._target = target
        if self._timer is not None:
            self._timer.cancel()
        self._timer = asyncio.get_running_loop().call_later(TERMINAL_RESIZE_DELAY, self._fire)

    def _fire(self) -> None:
        self._timer = None
        if not self.closed and not self._delivering and self._target != self._reported:
            self._delivering = True
            self._registry.core.spawn(self._deliver(), owner=self.owner_, name=f"on_resize of {self.id}")

    async def _deliver(self) -> None:
        try:
            while not self.closed and self._target is not None and self._target != self._reported:
                self._reported = target = self._target
                try:
                    result = self.handler.on_resize(target[1], target[2])
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 - handled like an Event callback failure
                    log.warning("on_resize of %s's Terminal handler failed", self.owner, exc_info=True)
        finally:
            self._delivering = False

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        super().close()


_HANDLES: dict[type[Any], type[EmbedImpl]] = {
    Image: EmbedImpl,
    Page: PageEmbedImpl,
    Screencast: ScreencastEmbedImpl,
    Browser: BrowserEmbedImpl,
    Terminal: TerminalEmbedImpl,
}


# --- instances and per-Client state ------------------------------------------------------


@dataclass(eq=False)
class _Instance:
    embed: EmbedImpl
    view: ViewImpl
    client: ClientState
    ready: int = 0  # the revision it reported ready for, 0 before
    gone: bool = False
    browser: BrowserState | None = None
    calls: deque[tuple[str, tuple[Any, ...]]] = field(default_factory=deque)
    running: bool = False

    @property
    def ref(self) -> EmbedInstance:
        return EmbedInstance(self.embed.id, self.view.id)


@dataclass(eq=False)
class _ClientEmbeds:
    opened: dict[EmbedId, int] = field(default_factory=dict)  # revision sent in EmbedOpen
    instances: dict[tuple[EmbedId, ViewId], _Instance] = field(default_factory=dict)
    refused: set[tuple[EmbedId, ViewId]] = field(default_factory=set)  # reported gone, until unplaced


class EmbedRegistry:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._embeds: dict[EmbedId, EmbedImpl] = {}
        self._clients: dict[str, _ClientEmbeds] = {}
        self._rates: dict[Owner, deque[float]] = {}

    # --- creation and budget --------------------------------------------------------------

    def check_budget(self, owner: Owner, extra: int) -> None:
        used = sum(e.size for e in self._embeds.values() if e.owner_ is owner)
        if used + extra > MAX_OWNER_EMBED_BYTES:
            raise ValueError("this owner's Embeds would exceed MAX_OWNER_EMBED_BYTES")

    def create(self, owner: Owner, content: Any, handler: Any) -> EmbedImpl:
        size = validate(content)
        self.check_budget(owner, size)
        embed = _HANDLES[type(content)](self, owner, content, handler, size)
        self._embeds[embed.id] = embed
        embed.untrack = owner.track(embed.close)
        return embed

    def get(self, id: EmbedId) -> EmbedImpl | None:
        return self._embeds.get(id)

    def updated(self, embed: EmbedImpl) -> None:
        for state in self._clients.values():
            for key, inst in state.instances.items():
                if inst.embed is embed:
                    inst.ready = 0
            state.refused = {k for k in state.refused if k[0] != embed.id}
        self.core.invalidate()

    def closed(self, embed: EmbedImpl) -> None:
        self._embeds.pop(embed.id, None)
        for client in self.core.clients.all():
            for view in client.layout.all_views():
                if view.embed is embed:
                    view.set_embed_unchecked(None)
        self.core.decorations.drop_embed(embed.id)
        self.core.invalidate()

    # --- the lifecycle (before each Frame) -------------------------------------------------

    def _state(self, client: ClientState) -> _ClientEmbeds:
        state = self._clients.get(client.id)
        if state is None:
            state = self._clients[client.id] = _ClientEmbeds()
        return state

    def _placed(self, client: ClientState) -> list[tuple[EmbedImpl, ViewImpl]]:
        """Every (Embed, View) placement in ``client``'s Layout, in Layout order."""
        out: list[tuple[EmbedImpl, ViewImpl]] = []
        seen: set[tuple[EmbedId, ViewId]] = set()
        layout = client.layout
        for view in [*layout.views(), *layout.floats()]:
            found = [view.embed] if view.embed is not None else []
            found += [b.embed for bs in self.core.decorations.blocks(view).values() for b in bs]
            for embed in found:
                key = (embed.id, view.id)
                if not embed.closed and key not in seen:
                    seen.add(key)
                    out.append((embed, view))
        return out

    def sync(self, client: ClientState) -> None:
        """Bring ``client``'s instances up to date with its Layout, queuing
        ``EmbedOpen`` and ``EmbedClose`` ahead of the Frame about to be built.
        """
        state = self._state(client)
        placed = self._placed(client)
        keys = {(e.id, v.id) for e, v in placed}
        state.refused &= keys
        drawable = client.hello.embeds
        web_cap = self.core.settings.get(core_settings.EMBEDS_MAX_WEB_VIEWS, GLOBAL)
        wanted: dict[tuple[EmbedId, ViewId], tuple[EmbedImpl, ViewImpl]] = {}
        web = 0
        for embed, view in placed:
            key = (embed.id, view.id)
            if isinstance(embed, TerminalEmbedImpl):
                wanted[key] = (embed, view)  # drawn by the core, whatever the Client draws
                continue
            if embed.kind not in drawable or key in state.refused:
                continue
            if embed.kind in (EmbedKind.PAGE, EmbedKind.BROWSER):
                if web >= web_cap:
                    continue
                web += 1
            wanted[key] = (embed, view)

        live = {embed.id for embed, _ in wanted.values() if not isinstance(embed, TerminalEmbedImpl)}
        for key, inst in list(state.instances.items()):
            if key in wanted:
                continue
            del state.instances[key]
            if inst.embed.id in live:
                client.output(EmbedClose(inst.embed.id, inst.view.id))
            reason = "closed" if inst.embed.closed else "view-closed" if inst.view.closed else "removed"
            self._gone(inst, reason)
        for eid in [e for e in state.opened if e not in live]:
            del state.opened[eid]
            client.output(EmbedClose(eid))

        for key, (embed, view) in wanted.items():
            if isinstance(embed, TerminalEmbedImpl):
                inst = state.instances.get(key)
                if inst is None:
                    inst = state.instances[key] = _Instance(embed, view, client)
                if inst.ready != embed.revision:
                    inst.ready = embed.revision
                    self._call(inst, "on_ready", inst.ref)
                continue
            if state.opened.get(embed.id) != embed.revision:
                state.opened[embed.id] = embed.revision
                client.output(self._open(embed))
                if isinstance(embed, ScreencastEmbedImpl) and embed.latest is not None:
                    client.output(embed.latest)
            if key not in state.instances:
                state.instances[key] = _Instance(embed, view, client)

        passing = client.keyboard.passing_through
        if passing is not None and (
            (passing.embed, passing.view) not in state.instances or client.layout.active.id != passing.view
        ):
            client.keyboard.end_pass_through()
        self.core.browser_asks.pump(client)
        self._terminal_sizes()

    def _terminal_sizes(self) -> None:
        """Give each Terminal the text area of the most recently focused
        View showing it, across all Clients (``TerminalHandler.on_resize``).
        Views laid out with no area (behind a tab) don't count.
        """
        from kelpye.implementations.core.geometry import compute

        best: dict[TerminalEmbedImpl, tuple[int, ViewId, int, int]] = {}
        for client in self.core.clients.all():
            layout = client.layout
            views = [v for v in [*layout.views(), *layout.floats()]
                     if isinstance(v.embed, TerminalEmbedImpl) and not v.embed.closed]
            if not views:
                continue
            boxes = compute(client).views
            for view in views:
                box = boxes.get(view.id)
                if box is None:
                    continue
                cols, rows = box.text.width - box.gutter_width, box.text.height
                term = view.embed
                assert isinstance(term, TerminalEmbedImpl)
                if cols > 0 and rows > 0 and (term not in best or view.focused_at > best[term][0]):
                    best[term] = (view.focused_at, view.id, cols, rows)
        for term, (_, view_id, cols, rows) in best.items():
            term.want_size(view_id, cols, rows)

    def _open(self, embed: EmbedImpl) -> EmbedOpen:
        return EmbedOpen(embed.id, embed.revision, embed.alt[:MAX_ALT_CHARS], embed.open_content, embed.owner_.label)

    def shown(self, client: ClientState, embed: EmbedId, view: ViewId) -> bool:
        """Whether the Frame being built places this instance."""
        state = self._clients.get(client.id)
        return state is not None and (embed, view) in state.instances

    def reset(self, client: ClientState) -> None:
        """``client`` starts reading output: every placed Embed is opened again."""
        self._state(client).opened.clear()

    def detached(self, client: ClientState) -> None:
        state = self._clients.pop(client.id, None)
        if state is not None:
            for inst in state.instances.values():
                self._gone(inst, "detached")

    # --- reading what an instance shows -------------------------------------------------------

    async def snapshot(self, ref: EmbedInstance) -> EmbedSnapshot:
        """``PluginApi.read_embed``. A Browser is captured from its Client;
        what the Client sends over a cap, or of another image type, is None.
        """
        embed = self.get(ref.embed)
        view = self.core.clients.view(ref.view)
        if embed is None or view is None or not self._shows(view, embed):
            raise ValueError(f"no instance of Embed {ref.embed} in View {ref.view}")
        content = embed.content
        snap = EmbedSnapshot(embed.kind, embed.owner, embed.alt)
        if isinstance(content, Image):
            return replace(snap, image=content)
        if isinstance(content, Page):
            return replace(snap, page=content)
        if isinstance(embed, ScreencastEmbedImpl):
            latest = embed.latest
            return replace(snap, image=Image(latest.data, latest.media_type, embed.alt) if latest else None)
        if isinstance(embed, TerminalEmbedImpl):
            return replace(snap, text=embed.text())
        state = self.browser_state(embed.id, view.id)
        captured = await view.client.capture(embed.id, view.id)
        if captured is None:
            return replace(snap, browser=state)
        return replace(snap, browser=state, text=_captured_text(captured.text),
                       image=_captured_image(captured.image, captured.media_type, embed.alt))

    def _shows(self, view: ViewImpl, embed: EmbedImpl) -> bool:
        """``embed`` is placed in ``view``: over it, or in rows between its lines."""
        if embed.closed:
            return False
        if view.embed is embed:
            return True
        return any(b.embed is embed for bs in self.core.decorations.blocks(view).values() for b in bs)

    # --- instances ---------------------------------------------------------------------------

    def instance(self, ref: EmbedInstance) -> _Instance | None:
        for state in self._clients.values():
            inst = state.instances.get((ref.embed, ref.view))
            if inst is not None:
                return inst
        return None

    def _instances_of(self, embed: EmbedImpl) -> list[_Instance]:
        return [i for s in self._clients.values() for i in s.instances.values() if i.embed is embed]

    def ready_instances(self, embed: EmbedImpl) -> list[EmbedInstance]:
        return [i.ref for i in self._instances_of(embed) if i.ready == embed.revision]

    def browser_state(self, embed: EmbedId, view: ViewId) -> BrowserState | None:
        inst = self.instance(EmbedInstance(embed, view))
        return inst.browser if inst is not None else None

    def _gone(self, inst: _Instance, reason: str) -> None:
        if inst.gone:
            return
        inst.gone = True
        self.core.browser_asks.instance_gone(inst)
        passing = inst.client.keyboard.passing_through
        if passing is not None and passing == inst.ref:
            inst.client.keyboard.end_pass_through()
        self._call(inst, "on_gone", inst.ref, reason)

    # --- owner → instances ---------------------------------------------------------------------

    def post(self, embed: EmbedImpl, encoded: str, to: EmbedInstance | None) -> None:
        for inst in self._instances_of(embed):
            if inst.ready == embed.revision and (to is None or to == inst.ref):
                inst.client.output(EmbedPost(embed.id, inst.view.id, encoded))

    def shown_screen(self, embed: TerminalEmbedImpl) -> None:
        """A Terminal has a new screen: mark the Clients drawing it dirty."""
        for client in {id(i.client): i.client for i in self._instances_of(embed)}.values():
            if client.session is not None:
                client.session.mark_dirty()

    def pushed(self, embed: ScreencastEmbedImpl) -> None:
        assert embed.latest is not None
        for client in self.core.clients.all():
            state = self._clients.get(client.id)
            if state is not None and state.opened.get(embed.id) == embed.revision:
                client.output(embed.latest)

    def browse(self, embed: EmbedImpl, action: BrowserAction, url: str, to: EmbedInstance | None) -> None:
        for inst in self._instances_of(embed):
            if to is None or to == inst.ref:
                inst.client.output(BrowserCommand(embed.id, inst.view.id, action, url))

    # --- reports --------------------------------------------------------------------------------

    def report(self, client: ClientState, report: ClientReport) -> None:
        """Handle a report from ``client`` (see the module docstring)."""
        if isinstance(report, AssetRequest):
            self._asset_request(client, report)
            return
        if isinstance(report, BrowserAsk):
            inst = self._reported(client, report.embed, report.view)
            if inst is not None:
                self.core.browser_asks.ask(client, inst, report)
            return
        if not isinstance(report, (EmbedReady, EmbedGone, EmbedMessage, EmbedLink, EmbedInputReport, BrowserReport)):
            return
        inst = self._reported(client, report.embed, report.view)
        if inst is None:
            return
        embed = inst.embed
        if isinstance(report, EmbedReady):
            if report.revision == embed.revision and inst.ready != embed.revision \
                    and self._state(client).opened.get(embed.id) == embed.revision:
                inst.ready = embed.revision
                self._call(inst, "on_ready", inst.ref)
        elif isinstance(report, EmbedGone):
            state = self._state(client)
            state.instances.pop((embed.id, inst.view.id), None)
            state.refused.add((embed.id, inst.view.id))
            self._gone(inst, _text(report.reason) or "gone")
            self.core.invalidate()
        elif isinstance(report, EmbedMessage):
            self._message(inst, report.json)
        elif isinstance(report, EmbedLink):
            if isinstance(embed, PageEmbedImpl) and _http(report.url) and len(report.url) <= MAX_REPORT_TEXT:
                self._call(inst, "on_link", inst.ref, report.url)
        elif isinstance(report, EmbedInputReport):
            self._input(inst, report)
        elif isinstance(report, BrowserReport):
            state = _browser_state(report.state)
            if isinstance(embed, BrowserEmbedImpl) and state is not None:
                inst.browser = state
                self._call(inst, "on_navigated", inst.ref, state)
                self.core.invalidate()

    def _reported(self, client: ClientState, embed: Any, view: Any) -> _Instance | None:
        state = self._clients.get(client.id)
        if state is None or not isinstance(embed, str) or not isinstance(view, str):
            return None
        inst = state.instances.get((EmbedId(embed), ViewId(view)))
        return None if inst is None or isinstance(inst.embed, TerminalEmbedImpl) else inst  # never sent to it

    def _message(self, inst: _Instance, encoded: Any) -> None:
        embed = inst.embed
        if (not isinstance(embed, PageEmbedImpl) or not embed.content.scripts or embed.handler is None
                or inst.ready != embed.revision):
            return
        if not isinstance(encoded, str) or len(encoded.encode("utf-8", "surrogatepass")) > MAX_MESSAGE_JSON_BYTES:
            return
        try:
            message = json.loads(encoded)
        except ValueError:
            return
        rate = self.core.settings.get(core_settings.EMBEDS_MESSAGE_RATE, GLOBAL)
        now = time.monotonic()
        times = self._rates.setdefault(embed.owner_, deque())
        while times and now - times[0] >= 1.0:
            times.popleft()
        if len(times) >= rate:
            return
        times.append(now)
        self._call(inst, "on_message", inst.ref, message)

    def _input(self, inst: _Instance, report: EmbedInputReport) -> None:
        if not isinstance(inst.embed, ScreencastEmbedImpl) or inst.client.keyboard.passing_through != inst.ref:
            return
        value = report.input
        if isinstance(value, str):
            if not value or len(value) > MAX_REPORT_TEXT:
                return
        elif isinstance(value, Pointer):
            if not all(math.isfinite(v) for v in (value.x, value.y, value.dx, value.dy)):
                return
            value = Pointer(value.kind, min(max(value.x, 0.0), 1.0), min(max(value.y, 0.0), 1.0),
                            value.button, value.mods, value.dx, value.dy)
            if value.kind is PointerKind.MOVE and inst.calls:
                name, args = inst.calls[-1]
                if name == "on_input" and isinstance(args[1], Pointer) and args[1].kind is PointerKind.MOVE:
                    inst.calls[-1] = (name, (args[0], value))  # latest-wins
                    return
        elif not isinstance(value, Key):
            return
        self._call(inst, "on_input", inst.ref, value)

    def _asset_request(self, client: ClientState, report: AssetRequest) -> None:
        sha = report.sha256
        if not isinstance(sha, str) or not _SHA256.match(sha):
            return
        session = client.session
        if session is None or session.sending_asset(sha):
            return
        state = self._clients.get(client.id)
        if state is not None:
            for eid, revision in state.opened.items():
                embed = self._embeds.get(eid)
                if embed is not None and embed.revision == revision and sha in embed.assets:
                    session.send_asset(sha, embed.assets[sha])
                    return
        client.output(AssetError(sha, "not an asset of an open Embed"))

    # --- handler calls -------------------------------------------------------------------------

    def _call(self, inst: _Instance, method: str, *args: Any) -> None:
        handler = inst.embed.handler
        if handler is None or not hasattr(handler, method):
            return
        inst.calls.append((method, args))
        if not inst.running:
            inst.running = True
            self.core.spawn(self._drain(inst), owner=inst.embed.owner_, name=f"embed handler of {inst.embed.id}")

    async def _drain(self, inst: _Instance) -> None:
        try:
            while inst.calls:
                method, args = inst.calls.popleft()
                try:
                    result = getattr(inst.embed.handler, method)(*args)
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 - handled like an Event callback failure
                    log.warning("%s of %s's Embed handler failed", method, inst.embed.owner, exc_info=True)
        finally:
            inst.running = False

    # --- Pass-through ---------------------------------------------------------------------------

    def check_pass_through(self, client: ClientState, instance: EmbedInstance) -> None:
        embed = self._embeds.get(instance.embed)
        view = self.core.clients.view(instance.view)
        if embed is None or view is None or view.client is not client:
            raise ValueError("the instance isn't in this Client's Layout")
        if (embed.id, view.id) not in {(e.id, v.id) for e, v in self._placed(client)}:
            raise ValueError("the instance isn't in this Client's Layout")
        if isinstance(embed.content, (Image, Terminal)) or (isinstance(embed.content, Page) and not embed.content.keys):
            raise ValueError("this Embed doesn't take keys")


def _captured_text(text: Any) -> str | None:
    if not isinstance(text, str) or len(text.encode("utf-8", "surrogatepass")) > MAX_CAPTURE_TEXT_BYTES:
        return None
    return text


def _captured_image(data: Any, media_type: Any, alt: str) -> Image | None:
    if not isinstance(data, bytes) or len(data) > MAX_CAPTURE_IMAGE_BYTES or not isinstance(media_type, str):
        return None
    try:
        _check_image(data, media_type)
    except ValueError:
        return None
    return Image(data, media_type, alt)


def _text(value: Any) -> str:
    return sanitize(value[:200]) if isinstance(value, str) else ""


def _browser_state(state: Any) -> BrowserState | None:
    if not isinstance(state, BrowserState) or not isinstance(state.url, str) or not isinstance(state.title, str):
        return None
    if len(state.url) > MAX_REPORT_TEXT or len(state.title) > MAX_REPORT_TEXT:
        return None
    flags = (state.secure, state.loading, state.can_go_back, state.can_go_forward)
    if not all(isinstance(f, bool) for f in flags):
        return None
    return state

