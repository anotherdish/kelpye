"""Converting file bytes to Buffer text and back (ADR 0007)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from kelpye.interfaces.text.codec import CodecInfo


@dataclass(frozen=True, slots=True)
class Decoded:
    """``text`` breaks lines only with ``"\\n"``; any other ``"\\r"`` is an
    ordinary character.

    ``read_only`` is True when the bytes could not be decoded faithfully
    (binary or invalid data). ``text`` is then a lossy rendering, and
    ``reason`` explains why. ``reason`` may also be set on a faithful decode,
    e.g. for mixed line endings.
    """

    text: str
    info: CodecInfo
    read_only: bool = False
    reason: str | None = None


class Codec(Protocol):
    def decode(self, data: bytes) -> Decoded:
        """Detect the encoding and line-ending style, then decode. Never raises.

        - Only UTF-8 is detected, so ``info.encoding`` is ``"utf-8"``. A
          leading UTF-8 BOM is removed and sets ``bom``.
        - Data containing a NUL byte is binary. Binary data and invalid UTF-8
          (overlong forms and encoded surrogates included) give
          ``read_only=True`` and text with U+FFFD replacements.
        - ``info.newline`` is CRLF only if the data has a ``"\\n"`` and every
          ``"\\n"`` follows a ``"\\r"``; each ``"\\r\\n"`` then becomes
          ``"\\n"``. Otherwise it is LF and every ``"\\r"`` is kept as an
          ordinary character. A file with both ``"\\r\\n"`` and a bare
          ``"\\n"`` is LF, with ``reason`` saying its line endings are mixed.

        So decoding loses nothing, and saving never rewrites line endings.
        """
        ...

    def encode(self, text: str, info: CodecInfo) -> bytes:
        """The inverse of ``decode``: with CRLF every ``"\\n"`` is written as
        ``"\\r\\n"``, and a BOM is written first when ``bom`` is set.

        ``encode(d.text, d.info) == data`` for any ``data`` that decodes with
        ``read_only=False``. Raises ValueError for an unsupported encoding.
        """
        ...
