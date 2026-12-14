"""The UTF-8 Codec (ADR 0007)."""

from __future__ import annotations

import codecs

from kelpye.implementations.core.interfaces.codec import Decoded
from kelpye.interfaces.text.codec import CodecInfo, Newline

_BOM = codecs.BOM_UTF8


class Utf8Codec:
    def decode(self, data: bytes) -> Decoded:
        bom = data.startswith(_BOM)
        body = data[len(_BOM) :] if bom else data
        if b"\0" in body:
            return self._lossy(body, bom, "binary data (contains NUL bytes)")
        try:
            # Python's strict decoder rejects overlong forms and encoded surrogates.
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return self._lossy(body, bom, "not valid UTF-8")
        breaks, crlf = text.count("\n"), text.count("\r\n")
        if breaks and crlf == breaks:
            return Decoded(text.replace("\r\n", "\n"), CodecInfo("utf-8", Newline.CRLF, bom))
        reason = "mixed line endings; kept as they are" if crlf else None
        return Decoded(text, CodecInfo("utf-8", Newline.LF, bom), reason=reason)

    def encode(self, text: str, info: CodecInfo) -> bytes:
        try:
            supported = codecs.lookup(info.encoding).name == "utf-8"
        except LookupError:
            supported = False
        if not supported:
            raise ValueError(f"unsupported encoding: {info.encoding!r}")
        if info.newline is Newline.CRLF:
            text = text.replace("\n", "\r\n")
        return (_BOM if info.bom else b"") + text.encode("utf-8")

    @staticmethod
    def _lossy(body: bytes, bom: bool, reason: str) -> Decoded:
        text = body.decode("utf-8", errors="replace")
        return Decoded(text, CodecInfo("utf-8", Newline.LF, bom), read_only=True, reason=reason)
