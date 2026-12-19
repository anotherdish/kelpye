"""Document sync, as pure functions: Buffer edits to LSP content changes,
and Locations to ``DocumentUri``s and back.

The documents implementation keeps, per (client, Buffer), the Text last
sent and its version; a flush turns ``Buffer.edits_since`` into one
``didChange`` per batch (``content_changes``), or one full-text change when
the edits are no longer available.
"""

from __future__ import annotations

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.text.text import PositionEncoding, Text
from kelpye.interfaces.text.undo import Batch


def content_changes(
    before: Text, batch: Batch, encoding: PositionEncoding
) -> list[lsp.TextDocumentContentChangePartial]:
    """``batch`` (ranges against ``before``) as incremental changes a server
    applies in order to ``before``'s text to get ``before.applied(batch)``;
    positions in ``encoding``'s code units."""
    from kelpye_core_plugins.lsp.implementations.sync import content_changes

    return content_changes(before, batch, encoding)


def uri_of(location: Location) -> str:
    """``file://`` URI of ``location``'s path, percent-encoded as
    ``Location.uri`` encodes it, whatever the Host: a server sees paths on
    its own Host."""
    from kelpye_core_plugins.lsp.implementations.sync import uri_of

    return uri_of(location)


def location_of(uri: str, host: HostId) -> Location | None:
    """The Location on ``host`` a server's ``file://`` URI names; None for
    another scheme, a relative or malformed one, or one naming a machine."""
    from kelpye_core_plugins.lsp.implementations.sync import location_of

    return location_of(uri, host)
