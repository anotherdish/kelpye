"""A client's log Buffer: stderr and lifecycle always, traffic with
``lsp.trace = messages``; sanitized and cut to the last ``MAX_LOG_BYTES``."""

from __future__ import annotations

import asyncio
import codecs
import json

from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.text.buffer import Buffer, Buffers
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.client import safe_text
from kelpye_core_plugins.lsp.interfaces import MAX_LOG_BYTES
from kelpye_core_plugins.lsp.interfaces.jsonrpc import Json

MAX_TRACED = 4000
"""The most characters of one traced message the log keeps."""
_KEEP = MAX_LOG_BYTES * 3 // 4
"""What is left after a cut, so cuts are rare."""


def clean(text: str) -> str:
    """``text`` safe to show: line breaks kept, every other unsafe character
    in its display form (``safe_text``)."""
    return "\n".join(safe_text(line) for line in text.split("\n"))


class ClientLog:
    """Appends are batched and written once per loop iteration, as ``owner``
    (the read-only Buffer's owner), so a chatty server costs one edit per
    burst rather than one per line."""

    def __init__(self, owner: ChildRegistrar, buffers: Buffers, name: str) -> None:
        self._owner = owner
        self._buffers = buffers
        with owner.acting():
            self.buffer: Buffer = buffers.create(name, listed=False, read_only=True)
        self.name = self.buffer.name
        self._pending: list[str] = []
        self._bytes = 0
        self._stderr = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def line(self, text: str) -> None:
        self._append(clean(text) + "\n")

    def stderr(self, chunk: bytes) -> None:
        self._append(clean(self._stderr.decode(chunk)))

    def traffic(self, direction: str, message: Json) -> None:
        text = json.dumps(message, ensure_ascii=False)
        if len(text) > MAX_TRACED:
            text = text[:MAX_TRACED] + "..."
        self.line(f"{'-->' if direction == 'send' else '<--'} {text}")

    def _append(self, text: str) -> None:
        if not text:
            return
        if not self._pending:
            asyncio.get_running_loop().call_soon(self._flush)
        self._pending.append(text)

    def _flush(self) -> None:
        text, self._pending = "".join(self._pending), []
        b = self.buffer
        if not text or self._buffers.get(b.id) is not b:
            return
        added = len(text.encode())
        with self._owner.acting():
            if added >= _KEEP:  # this burst alone fills the log: keep its tail
                text = _tail(text, _KEEP)
                b.apply([TextEdit(Range(Position(0, 0), _end(b)), text)])
                self._bytes = len(text.encode())
                return
            b.apply([TextEdit(Range(_end(b), _end(b)), text)])
            self._bytes += added
            if self._bytes > MAX_LOG_BYTES:
                whole = str(b.text)
                kept = _tail(whole, _KEEP)
                b.apply([TextEdit(Range(Position(0, 0), b.text.position_at(len(whole) - len(kept))), "")])
                self._bytes = len(kept.encode())


def _end(b: Buffer) -> Position:
    last = b.text.line_count - 1
    return Position(last, len(b.text.line(last)))


def _tail(text: str, max_bytes: int) -> str:
    """The end of ``text`` within ``max_bytes`` (UTF-8), from a line start when there is one."""
    data = text.encode()[-max_bytes:]
    tail = data.decode(errors="ignore")
    nl = tail.find("\n")
    return tail[nl + 1:] if 0 <= nl < len(tail) - 1 else tail
