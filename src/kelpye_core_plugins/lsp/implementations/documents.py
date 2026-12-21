"""Document sync for one client: the Buffers it has open (kept across
runs), and per run the text each was last sent as. ``didOpen``, coalesced
``didChange`` flushes from ``Buffer.edits_since`` (lsp/interfaces/sync.py),
``didSave`` and ``didClose``."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from lsprotocol import types as lsp

from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.text import Text
from kelpye_core_plugins.lsp.implementations.sync import content_changes, uri_of
from kelpye_core_plugins.lsp.interfaces.client import SENT_VERSIONS, Sent

if TYPE_CHECKING:
    from kelpye_core_plugins.lsp.implementations.client import LspClient


@dataclass
class _Sent:
    uri: str
    text: Text
    version: int
    earlier: deque[tuple[int, Text]] = field(default_factory=lambda: deque(maxlen=SENT_VERSIONS - 1))


class Documents:
    def __init__(self, client: LspClient) -> None:
        self._client = client
        self._members: dict[BufferId, Buffer] = {}
        self._sent: dict[BufferId, _Sent] = {}
        self._live = False
        self._dirty: dict[BufferId, Buffer] = {}

    def __len__(self) -> int:
        return len(self._members)

    def __contains__(self, buffer: Buffer) -> bool:
        return buffer.id in self._members

    def add(self, buffer: Buffer) -> None:
        self._members[buffer.id] = buffer
        if self._live and buffer.id not in self._sent:
            self._open(buffer)

    def ids(self) -> list[BufferId]:
        return list(self._members)

    def remove(self, id: BufferId) -> bool:
        """Close the Buffer with the server; False if it wasn't open with it."""
        self._dirty.pop(id, None)
        sent = self._sent.pop(id, None)
        if sent is not None:
            self._client.notify("textDocument/didClose", lsp.DidCloseTextDocumentParams(
                lsp.TextDocumentIdentifier(sent.uri)))
        return self._members.pop(id, None) is not None

    def open_all(self) -> None:
        """A run started: open every Buffer with it."""
        self._live = True
        for buffer in self._members.values():
            self._open(buffer)

    def reset(self) -> None:
        """A run ended: nothing is open with the server any more."""
        self._live = False
        self._sent.clear()
        self._dirty.clear()

    def sent(self, buffer: Buffer) -> Sent | None:
        sent = self._sent.get(buffer.id)
        return None if sent is None else Sent(sent.version, sent.text, tuple(sent.earlier))

    def changed(self, buffer: Buffer) -> None:
        """Schedule a flush, coalescing changes made in the same loop iteration."""
        if buffer.id not in self._sent:
            return
        if not self._dirty:
            asyncio.get_running_loop().call_soon(self._flush_dirty)
        self._dirty[buffer.id] = buffer

    def flush(self, buffer: Buffer) -> None:
        """Send ``buffer``'s changes since they were last sent."""
        self._dirty.pop(buffer.id, None)
        sent = self._sent.get(buffer.id)
        if sent is None or sent.version == buffer.version:
            return
        kind, _ = self._sync()
        now, version = buffer.text, buffer.version
        batches = buffer.edits_since(sent.version) if kind is lsp.TextDocumentSyncKind.Incremental else None
        changes: list[lsp.TextDocumentContentChangeEvent] = []
        if kind is not lsp.TextDocumentSyncKind.None_:
            if batches is None:
                changes.append(lsp.TextDocumentContentChangeWholeDocument(text=str(now)))
            else:
                before = sent.text
                for i, batch in enumerate(batches):
                    changes += content_changes(before, tuple(batch), self._client.encoding)
                    if i + 1 < len(batches):
                        before = before.applied(tuple(batch))
        sent.earlier.append((sent.version, sent.text))
        sent.text, sent.version = now, version
        if changes:
            self._client.notify("textDocument/didChange", lsp.DidChangeTextDocumentParams(
                lsp.VersionedTextDocumentIdentifier(version=version, uri=sent.uri), changes))

    def saved(self, buffer: Buffer) -> None:
        sent = self._sent.get(buffer.id)
        _, include_text = self._sync()
        if sent is None or include_text is None:
            return
        self.flush(buffer)
        self._client.notify("textDocument/didSave", lsp.DidSaveTextDocumentParams(
            lsp.TextDocumentIdentifier(sent.uri), text=str(buffer.text) if include_text else None))

    def _open(self, buffer: Buffer) -> None:
        assert buffer.location is not None
        sent = self._sent[buffer.id] = _Sent(uri_of(buffer.location), buffer.text, buffer.version)
        self._client.notify("textDocument/didOpen", lsp.DidOpenTextDocumentParams(lsp.TextDocumentItem(
            uri=sent.uri, language_id=self._client.spec.language_id(buffer.type), version=sent.version,
            text=str(sent.text))))

    def _flush_dirty(self) -> None:
        dirty, self._dirty = self._dirty, {}
        for buffer in dirty.values():
            self.flush(buffer)

    def _sync(self) -> tuple[lsp.TextDocumentSyncKind, bool | None]:
        """How changes are sent, and whether saves are (with the text, or
        None for not at all). A bare kind means saves without text, as
        VS Code reads it."""
        caps = self._client.capabilities
        sync = caps.text_document_sync if caps is not None else None
        if sync is None:
            return lsp.TextDocumentSyncKind.None_, None
        if not isinstance(sync, lsp.TextDocumentSyncOptions):
            return _kind(sync), False
        save = sync.save
        include = None if not save else bool(save.include_text) if isinstance(save, lsp.SaveOptions) else False
        return _kind(sync.change), include


def _kind(value: object) -> lsp.TextDocumentSyncKind:
    """An unknown kind means none: a server can't be sent what it didn't ask for."""
    try:
        return lsp.TextDocumentSyncKind(value)
    except ValueError:
        return lsp.TextDocumentSyncKind.None_
