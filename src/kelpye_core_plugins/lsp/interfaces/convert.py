"""LSP results to lang answers, and kelpye Positions to LSP, as pure,
bounded functions.

Positions in a server's results count ``encoding``'s code units; they are
converted against the Text the server answered about (a Buffer snapshot),
or, for a file with no Text given, taken as code points (an approximation
the lang Range rules allow for unopened files). Lists are cut to the
limits below; malformed items (an inverted range, an empty label, a bad
kind) are dropped, never raised.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, Text, TextEdit
from kelpye_core_plugins.lang.interfaces.edits import WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeLocation,
    CompletionItem,
    CompletionList,
    Diagnostic,
    Doc,
    HoverDoc,
    Symbol,
    WorkspaceSymbol,
)

LOCATIONS = 1000
SYMBOLS = 5000  # counting children
SYMBOL_DEPTH = 32
COMPLETION_ITEMS = 1000
CODE_ACTIONS = 100
DIAGNOSTICS_PER_FILE = 1000
DIAGNOSTIC_FILES = 5000
RELATED = 8  # related information per Diagnostic
LABEL = 256  # labels, titles, details, sources, codes (code points)
MESSAGE = 4 * 1024
DOC = 16 * 1024
HOVER = 64 * 1024

type Texts = Callable[[Location], Text | None]
"""The Text a file's ranges are against, if it is open; None: take units as
code points."""

type LspDoc = lsp.MarkupContent | lsp.MarkedString | Sequence[lsp.MarkedString]


def ranges(text: Text, encoding: PositionEncoding, rs: Sequence[lsp.Range]) -> list[Range]:
    """``rs`` against ``text``, forgiving as ``Text.from_units``. Raises
    ValueError if one is inverted."""
    from kelpye_core_plugins.lsp.implementations.convert import ranges

    return ranges(text, encoding, rs)


def to_lsp(text: Text, encoding: PositionEncoding, positions: Sequence[Position]) -> list[lsp.Position]:
    """``positions`` in ``text`` as LSP Positions. Raises ValueError for one
    that isn't valid in ``text``."""
    from kelpye_core_plugins.lsp.implementations.convert import to_lsp

    return to_lsp(text, encoding, positions)


def doc(value: LspDoc, limit: int = DOC) -> Doc | None:
    """A bare string is markdown, ``{language, value}`` a fenced code block,
    a list its parts joined by blank lines; cut to ``limit``. None if empty."""
    from kelpye_core_plugins.lsp.implementations.convert import doc

    return doc(value, limit)


def hover(result: lsp.Hover | None, text: Text, encoding: PositionEncoding) -> HoverDoc | None:
    from kelpye_core_plugins.lsp.implementations.convert import hover

    return hover(result, text, encoding)


def locations(
    result: lsp.Location | Sequence[lsp.Location] | Sequence[lsp.LocationLink] | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[CodeLocation, ...]:
    """A LocationLink is its ``target_selection_range``. URIs that aren't
    ``file://`` are dropped; files outside the server's root are kept."""
    from kelpye_core_plugins.lsp.implementations.convert import locations

    return locations(result, host, encoding, texts)


def symbols(
    result: Sequence[lsp.DocumentSymbol] | Sequence[lsp.SymbolInformation] | None,
    text: Text,
    encoding: PositionEncoding,
) -> tuple[Symbol, ...]:
    """A flat ``SymbolInformation`` has ``name_range == range``. Children
    deeper than SYMBOL_DEPTH are dropped; an unknown kind is VARIABLE."""
    from kelpye_core_plugins.lsp.implementations.convert import symbols

    return symbols(result, text, encoding)


def workspace_symbols(
    result: Sequence[lsp.SymbolInformation] | Sequence[lsp.WorkspaceSymbol] | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[WorkspaceSymbol, ...]:
    """A symbol located by URI only is at the start of its file."""
    from kelpye_core_plugins.lsp.implementations.convert import workspace_symbols

    return workspace_symbols(result, host, encoding, texts)


def workspace_edit(edit: lsp.WorkspaceEdit, host: HostId, encoding: PositionEncoding) -> WorkspaceEdit | None:
    """``document_changes`` if given, else ``changes``; ranges stay in
    ``encoding``'s units (``TextFileEdit.units``) for the applier to convert.
    A document's LSP version is its Buffer's ``version``. None if empty, or
    if any operation can't be converted (the whole edit is refused).
    Change annotations are ignored."""
    from kelpye_core_plugins.lsp.implementations.convert import workspace_edit

    return workspace_edit(edit, host, encoding)


def completion(
    result: lsp.CompletionList | Sequence[lsp.CompletionItem] | None,
    text: Text,
    encoding: PositionEncoding,
    position: Position,
) -> CompletionList:
    """The first COMPLETION_ITEMS items, each as ``completion_item`` with the
    list's ``item_defaults``."""
    from kelpye_core_plugins.lsp.implementations.convert import completion

    return completion(result, text, encoding, position)


def completion_item(
    item: lsp.CompletionItem,
    text: Text,
    encoding: PositionEncoding,
    position: Position,
    defaults: lsp.CompletionItemDefaults | None = None,
) -> CompletionItem | None:
    """The item's edit: its ``text_edit`` (an InsertReplaceEdit's insert
    range), else ``defaults.edit_range`` with ``text_edit_text``,
    ``insert_text`` or ``label``, else the word before ``position`` replaced
    by ``insert_text`` or ``label``. Snippets become their plain text (the
    label if one can't be parsed). ``data`` is the item, with the defaults'
    data. None if the edit isn't on ``position``'s line ending at it, or if
    an additional edit overlaps it or another."""
    from kelpye_core_plugins.lsp.implementations.convert import completion_item

    return completion_item(item, text, encoding, position, defaults)


def diagnostics(
    items: Sequence[lsp.Diagnostic],
    text: Text | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[Diagnostic, ...]:
    """One file's diagnostics against ``text`` (None: units as code points);
    related information against ``texts``. A missing severity is ERROR;
    ``data`` is the LSP Diagnostic, to give back in a code action request."""
    from kelpye_core_plugins.lsp.implementations.convert import diagnostics

    return diagnostics(items, text, host, encoding, texts)


def actions(
    items: Sequence[lsp.Command | lsp.CodeAction] | None,
    text: Text,
    host: HostId,
    encoding: PositionEncoding,
) -> tuple[CodeAction, ...]:
    """``data`` is the LSP Command or CodeAction. A kind lang can't parse is
    None."""
    from kelpye_core_plugins.lsp.implementations.convert import actions

    return actions(items, text, host, encoding)


def text_edits(edits: Sequence[lsp.TextEdit], text: Text, encoding: PositionEncoding) -> tuple[TextEdit, ...] | None:
    """Sorted by start (stable); None if any overlap or is inverted."""
    from kelpye_core_plugins.lsp.implementations.convert import text_edits

    return text_edits(edits, text, encoding)
