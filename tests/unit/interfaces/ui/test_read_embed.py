"""``PluginApi.read_embed`` (runtime/plugin.py, ui/embed.py
``EmbedSnapshot``): what one Embed instance shows, whoever owns it. A
Browser is read from its Client (ui/client.py ``EmbedCapture``); the test's
Driver acts as that Client. Runs over the wire too.
"""

from __future__ import annotations

import asyncio
import dataclasses
import struct
import zlib
from typing import Any

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import (
    CAPTURE_SECONDS,
    MAX_CAPTURE_IMAGE_BYTES,
    MAX_CAPTURE_TEXT_BYTES,
    EmbedCapture,
    EmbedCaptured,
)
from kelpye.interfaces.ui.embed import (
    Asset,
    Browser,
    EmbedId,
    EmbedInstance,
    EmbedKind,
    EmbedSnapshot,
    Image,
    Page,
    Screencast,
)
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import HELLO, Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import until

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals


def png_1x1() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


PNG = png_1x1()


def placed(api: UserApi, embed: Any) -> tuple[View, EmbedInstance]:
    v = view(api)
    v.set_embed(embed)
    return v, EmbedInstance(embed.id, v.id)


# --- Images, Pages and Screencasts ------------------------------------------------------


@async_test
async def test_an_image_snapshot_has_its_image() -> None:
    async with core(hello=EMBEDS) as (api, _):
        image = Image(PNG, "image/png", "a dot")
        _, instance = placed(api, api.embed(image))
        snap = await api.read_embed(instance)
        assert snap == EmbedSnapshot(EmbedKind.IMAGE, "user", "a dot", image=image)


@async_test
async def test_a_page_snapshot_has_its_content_as_given() -> None:
    async with core(hello=EMBEDS) as (api, _):
        page = Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="a page")
        _, instance = placed(api, api.embed(page))
        snap = await api.read_embed(instance)
        assert snap == EmbedSnapshot(EmbedKind.PAGE, "user", "a page", page=page)


@async_test
async def test_a_screencast_snapshot_has_its_newest_frame() -> None:
    async with core(hello=EMBEDS) as (api, _):
        cast = api.embed(Screencast("a cast"))
        _, instance = placed(api, cast)
        cast.push(PNG, "image/png")
        snap = await api.read_embed(instance)
        assert (snap.kind, snap.owner, snap.alt) == (EmbedKind.SCREENCAST, "user", "a cast")
        assert snap.image is not None and (snap.image.data, snap.image.media_type) == (PNG, "image/png")
        assert (snap.page, snap.browser, snap.text) == (None, None, None)


@async_test
async def test_any_owners_embed_can_be_read() -> None:
    async with core(hello=EMBEDS) as (api, _):
        other = api.child("other")
        _, instance = placed(api, other.embed(Image(PNG, "image/png", "theirs")))
        snap = await api.read_embed(instance)
        assert (snap.owner, snap.alt) == ("user:other", "theirs")


@async_test
async def test_reading_an_unknown_instance_raises_value_error() -> None:
    async with core(hello=EMBEDS) as (api, _):
        with pytest.raises(ValueError):
            await api.read_embed(EmbedInstance(EmbedId("no-such-embed"), view(api).id))


# --- Browsers ---------------------------------------------------------------------------


async def capture_request(d: Driver) -> EmbedCapture:
    def found() -> EmbedCapture | None:
        return next((o for o in d.outputs if isinstance(o, EmbedCapture)), None)

    await until(lambda: found() is not None)
    request = found()
    assert request is not None
    return request


async def read_browser(
    api: UserApi, d: Driver | None, answer: Any = None, *, answered: bool = True
) -> tuple[EmbedSnapshot, EmbedCapture]:
    """Read a Browser instance, answering the capture with ``answer(request)``."""
    assert d is not None
    _, instance = placed(api, api.embed(Browser("https://example.com", "the web")))
    reading = asyncio.create_task(api.read_embed(instance))
    request = await capture_request(d)
    if answered:
        await d.session.report(answer(request))
    return await asyncio.wait_for(reading, CAPTURE_SECONDS + 2), request


@async_test
async def test_a_browser_is_captured_from_its_client() -> None:
    async with core(hello=EMBEDS) as (api, d):
        snap, request = await read_browser(
            api, d, lambda r: EmbedCaptured(r.request, "page text", PNG, "image/png")
        )
        assert (snap.kind, snap.alt, snap.text) == (EmbedKind.BROWSER, "the web", "page text")
        assert snap.image is not None and (snap.image.data, snap.image.media_type) == (PNG, "image/png")
        assert request.view == view(api).id


@async_test
async def test_a_client_that_cannot_capture_gives_none_fields() -> None:
    async with core(hello=EMBEDS) as (api, d):
        snap, _ = await read_browser(api, d, lambda r: EmbedCaptured(r.request, None, None))
        assert (snap.kind, snap.text, snap.image) == (EmbedKind.BROWSER, None, None)


def test_a_missing_answer_gives_none_fields() -> None:
    async def body() -> None:
        async with core(hello=EMBEDS) as (api, d):
            snap, _ = await read_browser(api, d, answered=False)
            assert (snap.kind, snap.text, snap.image) == (EmbedKind.BROWSER, None, None)

    asyncio.run(asyncio.wait_for(body(), CAPTURE_SECONDS + 8))


@pytest.mark.security
@async_test
async def test_captured_text_over_its_cap_becomes_none() -> None:
    async with core(hello=EMBEDS) as (api, d):
        text = "x" * (MAX_CAPTURE_TEXT_BYTES + 1)
        snap, _ = await read_browser(api, d, lambda r: EmbedCaptured(r.request, text, PNG, "image/png"))
        assert snap.text is None and snap.image is not None


@pytest.mark.security
@async_test
async def test_a_captured_image_over_its_cap_becomes_none() -> None:
    async with core(hello=EMBEDS) as (api, d):
        image = PNG + b"\x00" * MAX_CAPTURE_IMAGE_BYTES
        snap, _ = await read_browser(api, d, lambda r: EmbedCaptured(r.request, "t", image, "image/png"))
        assert snap.image is None and snap.text == "t"


@pytest.mark.security
@pytest.mark.parametrize("media_type", ["image/gif", "image/svg+xml", "text/html"])
@async_test
async def test_a_captured_image_of_another_media_type_becomes_none(media_type: str) -> None:
    async with core(hello=EMBEDS) as (api, d):
        snap, _ = await read_browser(api, d, lambda r: EmbedCaptured(r.request, "t", PNG, media_type))
        assert snap.image is None and snap.text == "t"
