"""``PluginApi.read_embed`` (runtime/plugin.py, ui/embed.py
``EmbedSnapshot``): what one Embed instance shows, whoever owns it.
Runs over the wire too.
"""

from __future__ import annotations

import dataclasses
import struct
import zlib
from typing import Any

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.embed import (
    Asset,
    EmbedId,
    EmbedInstance,
    EmbedKind,
    EmbedSnapshot,
    Image,
    Page,
    Screencast,
)
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import HELLO, async_test, core, view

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
        assert (snap.page, snap.text) == (None, None)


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
