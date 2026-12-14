"""How a Buffer's file is encoded on disk (ADR 0007). Decoding and encoding
themselves are core-only (``kelpye.implementations.core.interfaces.codec``).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Newline(StrEnum):
    LF = "\n"
    CRLF = "\r\n"


@dataclass(frozen=True, slots=True)
class CodecInfo:
    """What the core needs to write a Buffer back in its original byte form."""

    encoding: str
    newline: Newline
    bom: bool = False
