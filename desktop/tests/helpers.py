"""Values shared by the desktop tests."""

from __future__ import annotations

import asyncio
import hashlib
import struct
import zlib
from dataclasses import replace
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from kelpye.desktop.interfaces.launcher import CoreUnavailable
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import (
    Hello,
    Session,
    start_core,
    AssetRef,
    EmbedOpen,
    EmbedPlacement,
    Font,
    Frame,
    Line,
    OpenImage,
    Outline,
    Rect,
    ResolvedStyle,
    Run,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.view import ViewId

STYLES = (ResolvedStyle("#d4d4d4", "#1e1e1e"), ResolvedStyle("#1e1e1e", "#d4d4d4", bold=True))
V1, V2, ECHO = ViewId("v1"), ViewId("v2"), ViewId("echo")


def png(width: int = 1, height: int = 1) -> bytes:
    """A PNG of ``width`` by ``height`` red pixels."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress((b"\x00" + b"\xff\x00\x00" * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def image(embed: str, data: bytes, *, revision: int = 1, media_type: str = "image/png", **ref: object) -> EmbedOpen:
    fields: dict[str, object] = {
        "path": "a.png", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "media_type": media_type,
    }
    fields.update(ref)
    return EmbedOpen(EmbedId(embed), revision, "an image", OpenImage(AssetRef(**fields)))  # type: ignore[arg-type]


def frame(
    lines: dict[int, str] | None = None,
    *,
    id: int = 1,
    seq: int = 0,
    embeds: tuple[tuple[str, ViewId, Rect], ...] = (),
    area: Rect = Rect(0, 0, 80, 23),
    cursor: object = None,
    floats: tuple[ViewFrame, ...] = (),
    text: Rect | None = None,
    outline: Outline | None = None,
    styles: tuple[ResolvedStyle, ...] = STYLES,
    backdrop: int = 0,
) -> Frame:
    """A Frame with one View ``v1`` of ``lines`` (row: text, relative to
    ``text``, which defaults to ``area``) and an empty Echo Area."""
    placements = {}
    for embed, view, clip in embeds:
        placements.setdefault(view, []).append(EmbedPlacement(EmbedId(embed), clip, clip))
    view = ViewFrame(
        V1, area, 0,
        tuple(Line(row, row, (Run(text, 0),)) for row, text in sorted((lines or {}).items())),
        text or area,
        embeds=tuple(placements.get(V1, ())),
        outline=outline,
    )
    floats = tuple(
        f if f.view not in placements else replace(f, embeds=tuple(placements[f.view]))
        for f in floats
    )
    echo_area = Rect(area.top + area.height, 0, area.width, 1)
    echo = ViewFrame(ECHO, echo_area, 0, (), echo_area)
    return Frame(id, seq, styles, (view,), echo, V1, Font("monospace", 11.0), backdrop=backdrop, floats=floats,
                 cursor=cursor)  # type: ignore[arg-type]


class InProcess:
    """A Launcher whose core runs in the wire thread's own event loop.
    While ``fail`` is set it reports that no core is reachable."""

    def __init__(self, init: Callable[[UserApi], None] = lambda api: None) -> None:
        self.init = init
        self.core: Any = None
        self.log = Path("/nonexistent/core.log")
        self.socket = Path("/nonexistent/socket")
        self.fail = False
        self.attached: list[Hello] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._dropped: asyncio.Event | None = None

    def drop(self) -> None:
        """Break the connection, as a crashed core or a lost socket would. Any thread."""
        assert self._loop is not None and self._dropped is not None
        self._loop.call_soon_threadsafe(self._dropped.set)

    async def attach(self, hello: Hello, *, start: bool) -> Session:
        if self.fail:
            raise CoreUnavailable("nothing there", self.log)
        if self.core is None:
            self.core = await start_core(config_dir=None, init=self.init)
        self.attached.append(hello)
        self._loop, self._dropped = asyncio.get_running_loop(), asyncio.Event()
        return _Droppable(await self.core.attach(hello), self._dropped)  # type: ignore[return-value]


class _Droppable:
    def __init__(self, inner: Session, dropped: asyncio.Event) -> None:
        self._inner, self._dropped = inner, dropped

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def output(self) -> AsyncIterator[Any]:
        it = aiter(self._inner.output())
        stop = asyncio.ensure_future(self._dropped.wait())
        try:
            while True:
                nxt = asyncio.ensure_future(anext(it))
                await asyncio.wait({nxt, stop}, return_when=asyncio.FIRST_COMPLETED)
                if stop.done():
                    nxt.cancel()
                    raise ConnectionResetError("connection reset")
                try:
                    yield nxt.result()
                except StopAsyncIteration:
                    return
        finally:
            stop.cancel()
