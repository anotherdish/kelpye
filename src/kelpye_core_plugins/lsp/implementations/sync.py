"""Document sync as pure functions (lsp/interfaces/sync.py)."""

from __future__ import annotations

from itertools import groupby

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.text.text import PositionEncoding, Text
from kelpye.interfaces.text.undo import Batch


def content_changes(
    before: Text, batch: Batch, encoding: PositionEncoding
) -> list[lsp.TextDocumentContentChangePartial]:
    # Every range refers to ``before``, so changes go last-first: a change
    # never moves the positions of those sent after it. Same-start edits
    # (at most one of them non-empty) are one change, their texts joined in
    # list order, which is how ``Text.applied`` places them.
    starts = [e.range.start for e in batch]
    units = before.to_units([*starts, *(e.range.end for e in batch)], encoding)
    order = sorted(range(len(batch)), key=lambda i: (starts[i], i))
    changes: list[lsp.TextDocumentContentChangePartial] = []
    for _, group in groupby(order, key=lambda i: starts[i]):
        same = list(group)
        first = same[0]
        end = max(same, key=lambda i: batch[i].range.end)
        text = "".join(batch[i].text for i in same)
        if batch[end].range.empty and not text:
            continue
        (sl, sc), (el, ec) = units[first], units[len(batch) + end]
        changes.append(
            lsp.TextDocumentContentChangePartial(range=lsp.Range(lsp.Position(sl, sc), lsp.Position(el, ec)), text=text)
        )
    changes.reverse()
    return changes


def uri_of(location: Location) -> str:
    return Location(LOCAL, location.path).uri()


def location_of(uri: str, host: HostId) -> Location | None:
    if uri[:7].lower() != "file://":
        return None
    try:
        local = Location.parse(uri)
    except ValueError:
        return None
    return Location(host, local.path)
