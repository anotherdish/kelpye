"""Converting file bytes to Buffer text and back (ADR 0007)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from pye.interfaces.text.codec import CodecInfo


@dataclass(frozen=True, slots=True)
class Decoded:
    """``text`` uses only ``"\\n"`` line endings.

    ``read_only`` is True when the bytes could not be decoded faithfully
    (binary or invalid data). ``text`` is then a lossy rendering, and
    ``reason`` explains why.
    """

    text: str
    info: CodecInfo
    read_only: bool = False
    reason: str | None = None


class Codec(Protocol):
    def decode(self, data: bytes) -> Decoded:
        """Detect the encoding and line-ending style, then decode.

        Never raises on bad input; it returns ``read_only=True`` instead. A file
        with mixed line endings decodes with the most common one, and
        ``reason`` says so.
        """
        ...

    def encode(self, text: str, info: CodecInfo) -> bytes:
        """The inverse of ``decode``: ``encode(d.text, d.info) == data`` for any
        input that decodes with ``read_only=False`` and a single line-ending style.
        """
        ...
