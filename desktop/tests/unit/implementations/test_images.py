"""Decoding untrusted Image Embeds (desktop implementations/images.py)."""

from __future__ import annotations

import struct
import zlib

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage, QImageWriter
from pytestqt.qtbot import QtBot

from kelpye.desktop.implementations.images import MAX_SIDE, Decoder, Pixmaps, decode, install_limits
from kelpye.desktop.interfaces.screen import Decode
from tests.helpers import png


def encoded(fmt: str, w: int = 4, h: int = 3) -> bytes:
    img = QImage(w, h, QImage.Format.Format_RGB32)
    img.fill(0x336699)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    assert QImageWriter(buf, fmt.encode()).write(img)
    return bytes(buf.data().data())


def png_header(w: int, h: int) -> bytes:
    """A PNG whose header claims ``w`` by ``h`` and whose data is a few bytes."""
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    body = b"IHDR" + ihdr
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + body + struct.pack(">I", zlib.crc32(body)) + b"\0" * 32


@pytest.mark.parametrize(("fmt", "media_type"), [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_decodes_each_supported_type(qapp: object, fmt: str, media_type: str) -> None:
    out = decode(encoded(fmt), media_type)
    assert isinstance(out, QImage) and (out.width(), out.height()) == (4, 3)


@pytest.mark.security
def test_the_named_decoder_is_used_whatever_the_data_is(qapp: object) -> None:
    # PNG bytes claimed as JPEG are not sniffed and decoded as PNG.
    assert isinstance(decode(png(), "image/jpeg"), str)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>'
    assert decode(svg, "image/svg+xml") == "unsupported image type"
    assert decode(b"GIF89a\x01\x00\x01\x00", "image/gif") == "unsupported image type"


@pytest.mark.security
@pytest.mark.parametrize(("w", "h"), [(MAX_SIDE + 1, 1), (1, MAX_SIDE + 1), (10_000, 10_000), (0, 5)])
def test_oversized_images_are_refused_before_decoding(qapp: object, w: int, h: int) -> None:
    out = decode(png_header(w, h), "image/png")
    assert out in ("image is too large", "unreadable image")


@pytest.mark.security
def test_garbage_is_a_reason_not_an_exception(qapp: object) -> None:
    for data in (b"", b"\x89PNG\r\n\x1a\n", png()[:30], b"\xff\xd8\xff" + b"\0" * 64):
        for media_type in ("image/png", "image/jpeg", "image/webp"):
            assert isinstance(decode(data, media_type), str)


@pytest.mark.security
def test_the_allocation_limit_backs_up_the_size_check(qapp: object) -> None:
    from PySide6.QtGui import QImageReader

    install_limits()
    assert 0 < QImageReader.allocationLimit() <= 256


def test_the_decoder_reports_on_the_gui_thread(qtbot: QtBot) -> None:
    d = Decoder()
    with qtbot.waitSignal(d.decoded, timeout=5000) as sig:
        d.submit(Decode("abc", "image/png", png(2, 2)))
    assert sig.args is not None
    sha, out = sig.args
    assert sha == "abc" and isinstance(out, QImage)
    assert d.wait()


def test_pixmaps_drop_the_least_recently_used_past_the_limit(qapp: object) -> None:
    img = QImage(10, 10, QImage.Format.Format_RGB32)  # 400 bytes
    p = Pixmaps(limit=1000)
    assert p.add("a", img) and p.add("b", img)
    assert p.get("a") is not None  # a is now the most recent
    p.add("c", img)
    assert p.get("b") is None and p.get("a") is not None and p.get("c") is not None
    assert not p.add("big", QImage(20, 20, QImage.Format.Format_RGB32))
    p.keep_only({"c"})
    assert p.get("a") is None and p.get("c") is not None

