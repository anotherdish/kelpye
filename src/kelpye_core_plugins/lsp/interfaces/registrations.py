"""Dynamic registration (``client/registerCapability``): which methods a
server may register, and whether a registration's document selector covers
a file.
"""

from __future__ import annotations

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import Location

HONOURED: frozenset[str] = frozenset({
    lsp.TEXT_DOCUMENT_HOVER,
    lsp.TEXT_DOCUMENT_DEFINITION,
    lsp.TEXT_DOCUMENT_DECLARATION,
    lsp.TEXT_DOCUMENT_TYPE_DEFINITION,
    lsp.TEXT_DOCUMENT_IMPLEMENTATION,
    lsp.TEXT_DOCUMENT_REFERENCES,
    lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL,
    lsp.WORKSPACE_SYMBOL,
    lsp.TEXT_DOCUMENT_RENAME,
    lsp.TEXT_DOCUMENT_CODE_ACTION,
    lsp.WORKSPACE_EXECUTE_COMMAND,
    lsp.TEXT_DOCUMENT_FORMATTING,
    lsp.TEXT_DOCUMENT_RANGE_FORMATTING,
    lsp.TEXT_DOCUMENT_COMPLETION,
})
"""The methods a server's registrations are kept for; others are accepted
and ignored."""

MAX_PATTERN = 1024
"""The longest glob pattern matched; a longer one matches nothing."""
MAX_ALTERNATIVES = 32
"""The most ``{a,b}`` alternatives a pattern may have; more matches nothing."""


def matches(selector: lsp.DocumentSelector | None, location: Location, language_id: str) -> bool:
    """Whether ``selector`` covers the file at ``location`` whose language
    is ``language_id``. None covers every file. Filters are OR'd; within
    one, ``language``, ``scheme`` (only ``file`` matches) and ``pattern``
    are AND'd. ``pattern`` is an LSP glob (``*``, ``**``, ``?``, ``{a,b}``,
    ``[...]``) over the whole path, or a ``RelativePattern`` under its base
    folder. Notebook cell filters never match.
    """
    from kelpye_core_plugins.lsp.implementations.registrations import matches

    return matches(selector, location, language_id)
