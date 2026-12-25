"""Helpers for the presentation tests: a Client that records every output in
order, and readers for Frames. Everything goes through the public harness
and the Client contract.
"""

from __future__ import annotations

import asyncio
import inspect
import struct
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import (
    Frame,
    Hello,
    Line,
    ResolvedStyle,
    ServerOutput,
    Session,
    ViewFrame,
    WindowFocus,
)
from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.ui.embed import EmbedKind
from kelpye.interfaces.ui.view import Wrap
from tests.unit.interfaces.harness import HELLO, Driver, Setup, clients_core, core

ALL_KINDS = frozenset(EmbedKind) - {EmbedKind.TERMINAL}  # the core draws Terminals
HELLO_EMBEDS = Hello(**{**{f: getattr(HELLO, f) for f in HELLO.__dataclass_fields__}, "embeds": ALL_KINDS})


class Recorder(Driver):
    """A Driver that also keeps every output, Frames included, in order."""

    def __init__(self, session: Session) -> None:
        self.log: list[ServerOutput] = []
        super().__init__(session)

    async def _read(self) -> None:
        async for out in self.session.output():
            async with self._changed:
                self.log.append(out)
                if isinstance(out, Frame):
                    self.frame = out
                else:
                    self.outputs.append(out)
                self._changed.notify_all()

    async def refresh(self) -> Frame:
        """Handle one no-op input, so the next Frame shows every change so far."""
        await self.send(WindowFocus(True))
        assert self.frame is not None
        return self.frame

    async def wait_for(self, pred: Callable[[], bool], timeout: float = 5.0) -> None:
        async def poll() -> None:
            async with self._changed:
                await self._changed.wait_for(pred)

        await asyncio.wait_for(poll(), timeout)

    def of(self, kind: type[Any]) -> list[Any]:
        return [m for m in self.log if isinstance(m, kind)]


@asynccontextmanager
async def client(setup: Setup | None = None, *, hello: Hello = HELLO_EMBEDS) -> AsyncIterator[tuple[UserApi, Recorder]]:
    """A core with one recording Client that can draw every Embed kind, its
    lines unwrapped (``ui.wrap`` off) so cells match Buffer columns.
    """

    async def unwrapped(api: UserApi) -> None:
        api.values.set(cs.WRAP, Wrap.OFF)
        if setup is not None and inspect.isawaitable(result := setup(api)):
            await result

    async with core(unwrapped, attach=False) as (api, _):
        rec = Recorder(await clients_core(api).attach(hello))
        try:
            await rec.refresh()
            yield api, rec
        finally:
            await rec.close()


async def attach(api: UserApi, hello: Hello = HELLO_EMBEDS) -> Recorder:
    rec = Recorder(await clients_core(api).attach(hello))
    await rec.refresh()
    return rec


def text(line: Line) -> str:
    return "".join(r.text for r in line.runs)


def gutter(line: Line) -> str:
    return "".join(r.text for r in line.gutter)


def view_frame(frame: Frame, view: str) -> ViewFrame:
    for vf in (*frame.views, *frame.floats, frame.echo):
        if vf.view == view:
            return vf
    raise AssertionError(f"{view} isn't in the Frame")


def line_at(vf: ViewFrame, number: int) -> Line:
    for line in vf.lines:
        if line.number == number:
            return line
    raise AssertionError(f"line {number} isn't drawn")


def styled(frame: Frame, line: Line) -> list[tuple[str, ResolvedStyle]]:
    """``(text, style)`` per run of ``line``."""
    return [(r.text, frame.styles[r.style]) for r in line.runs]


def style_at(frame: Frame, line: Line, col: int) -> ResolvedStyle:
    """The style of the ``col``-th character of ``line``'s runs."""
    for r in line.runs:
        if col < len(r.text):
            return frame.styles[r.style]
        col -= len(r.text)
    raise AssertionError("past the end of the line")


def bar_texts(frame: Frame) -> list[str]:
    return ["".join(r.text for r in b.runs) for b in frame.bars]


def png(width: int = 1, height: int = 1) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")
