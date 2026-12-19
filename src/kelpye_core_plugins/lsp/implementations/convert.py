"""LSP results to lang answers (lsp/interfaces/convert.py)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from itertools import groupby

import attrs
from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, Text, TextEdit
from kelpye_core_plugins.lang.interfaces.edits import (
    CreateFile,
    DeleteFile,
    FileOperation,
    IfExists,
    RenameFile,
    TextFileEdit,
    WorkspaceEdit,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeActionKind,
    CodeLocation,
    CompletionItem,
    CompletionList,
    Diagnostic,
    DiagnosticTag,
    Doc,
    HoverDoc,
    ItemKind,
    Markup,
    Severity,
    Symbol,
    SymbolKind,
    WorkspaceSymbol,
)
from kelpye_core_plugins.lsp.interfaces.convert import (
    CODE_ACTIONS,
    COMPLETION_ITEMS,
    DIAGNOSTICS_PER_FILE,
    DOC,
    HOVER,
    LABEL,
    LOCATIONS,
    MESSAGE,
    RELATED,
    SYMBOL_DEPTH,
    SYMBOLS,
    LspDoc,
    Texts,
)
from kelpye_core_plugins.lsp.interfaces.sync import location_of

# LSP numbers its kinds from 1 in these enums' order.
_SYMBOL_KINDS = dict(enumerate(SymbolKind, start=1))
_ITEM_KINDS = dict(enumerate(ItemKind, start=1))
_TAGS = {
    lsp.DiagnosticTag.Unnecessary: DiagnosticTag.UNNECESSARY,
    lsp.DiagnosticTag.Deprecated: DiagnosticTag.DEPRECATED,
}


# --- positions ------------------------------------------------------------------------


def _spans(text: Text | None, encoding: PositionEncoding, rs: Sequence[lsp.Range]) -> list[Range | None]:
    """``rs`` against ``text`` in one conversion (no Text: units as code
    points); None for an inverted or unrepresentable one."""
    units = [(p.line, p.character) for r in rs for p in (r.start, r.end)]
    try:
        points = text.from_units(units, encoding) if text is not None else [Position(*u) for u in units]
    except ValueError:
        return [None] * len(rs)
    return [_range(points[2 * i], points[2 * i + 1]) for i in range(len(rs))]


def _range(start: Position, end: Position) -> Range | None:
    return Range(start, end) if start <= end else None


def _located(
    pairs: Sequence[tuple[str, lsp.Range]], host: HostId, encoding: PositionEncoding, texts: Texts
) -> list[CodeLocation | None]:
    """Each ``(uri, range)`` as a CodeLocation, converting each file's ranges
    at once; None for a URI or range that can't be."""
    out: list[CodeLocation | None] = [None] * len(pairs)
    by_file: dict[Location, list[int]] = {}
    for i, (uri, _) in enumerate(pairs):
        if (location := location_of(uri, host)) is not None:
            by_file.setdefault(location, []).append(i)
    for location, indices in by_file.items():
        spans = _spans(texts(location), encoding, [pairs[i][1] for i in indices])
        for i, span in zip(indices, spans, strict=True):
            out[i] = CodeLocation(location, span) if span is not None else None
    return out


def ranges(text: Text, encoding: PositionEncoding, rs: Sequence[lsp.Range]) -> list[Range]:
    spans = _spans(text, encoding, rs)
    converted = [s for s in spans if s is not None]
    if len(converted) != len(spans):
        raise ValueError("an inverted or unrepresentable LSP range")
    return converted


def to_lsp(text: Text, encoding: PositionEncoding, positions: Sequence[Position]) -> list[lsp.Position]:
    return [lsp.Position(line, col) for line, col in text.to_units(positions, encoding)]


def _cut(value: str | None, limit: int = LABEL) -> str | None:
    return value[:limit] if value else None


# --- docs and hover -------------------------------------------------------------------


def _marked(value: lsp.MarkedString) -> str:
    if isinstance(value, str):
        return value
    return f"```{value.language}\n{value.value}\n```"


def doc(value: LspDoc, limit: int = DOC) -> Doc | None:
    if isinstance(value, lsp.MarkupContent):
        markup = Markup.MARKDOWN if value.kind == lsp.MarkupKind.Markdown else Markup.PLAIN
        text = value.value
    elif isinstance(value, str | lsp.MarkedStringWithLanguage):
        markup, text = Markup.MARKDOWN, _marked(value)
    else:
        markup, text = Markup.MARKDOWN, "\n\n".join(t for t in map(_marked, value) if t)
    text = text[:limit]
    return Doc(text, markup) if text.strip() else None


def hover(result: lsp.Hover | None, text: Text, encoding: PositionEncoding) -> HoverDoc | None:
    if result is None or (contents := doc(result.contents, HOVER)) is None:
        return None
    span = _spans(text, encoding, [result.range])[0] if result.range is not None else None
    return HoverDoc(contents, span)


# --- locations and symbols ------------------------------------------------------------


def locations(
    result: lsp.Location | Sequence[lsp.Location] | Sequence[lsp.LocationLink] | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[CodeLocation, ...]:
    items: Sequence[lsp.Location | lsp.LocationLink] = (
        [] if result is None else [result] if isinstance(result, lsp.Location) else result
    )
    pairs = [
        (i.target_uri, i.target_selection_range) if isinstance(i, lsp.LocationLink) else (i.uri, i.range)
        for i in items[:LOCATIONS]
    ]
    return tuple(c for c in _located(pairs, host, encoding, texts) if c is not None)


def _kind(value: int) -> SymbolKind:
    return _SYMBOL_KINDS.get(value, SymbolKind.VARIABLE)


def symbols(
    result: Sequence[lsp.DocumentSymbol] | Sequence[lsp.SymbolInformation] | None,
    text: Text,
    encoding: PositionEncoding,
) -> tuple[Symbol, ...]:
    # Preorder within the limits, every range converted at once, then built
    # bottom-up: a node's children all follow it.
    nodes: list[tuple[lsp.DocumentSymbol | lsp.SymbolInformation, int]] = []
    stack: list[tuple[lsp.DocumentSymbol | lsp.SymbolInformation, int, int]] = [
        (s, 0, -1) for s in reversed(result or ())
    ]
    while stack and len(nodes) < SYMBOLS:
        node, depth, parent = stack.pop()
        nodes.append((node, parent))
        if isinstance(node, lsp.DocumentSymbol) and depth + 1 < SYMBOL_DEPTH:
            stack.extend((c, depth + 1, len(nodes) - 1) for c in reversed(node.children or ()))
    spans = _spans(
        text,
        encoding,
        [
            r
            for node, _ in nodes
            for r in (
                (node.range, node.selection_range)
                if isinstance(node, lsp.DocumentSymbol)
                else (node.location.range,) * 2
            )
        ],
    )
    children: list[list[Symbol]] = [[] for _ in nodes]
    top: list[Symbol] = []
    for i in reversed(range(len(nodes))):
        node, parent = nodes[i]
        full, name = spans[2 * i], spans[2 * i + 1]
        if full is None or name is None:
            continue
        symbol = Symbol(
            name=node.name[:LABEL],
            kind=_kind(node.kind),
            range=full,
            name_range=name,
            detail=_cut(node.detail) if isinstance(node, lsp.DocumentSymbol) else None,
            children=tuple(reversed(children[i])),
        )
        (children[parent] if parent >= 0 else top).append(symbol)
    return tuple(reversed(top))


_START = lsp.Range(lsp.Position(0, 0), lsp.Position(0, 0))


def workspace_symbols(
    result: Sequence[lsp.SymbolInformation] | Sequence[lsp.WorkspaceSymbol] | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[WorkspaceSymbol, ...]:
    items = list(result or ())[:SYMBOLS]
    pairs = [(s.location.uri, s.location.range if isinstance(s.location, lsp.Location) else _START) for s in items]
    return tuple(
        WorkspaceSymbol(name=s.name[:LABEL], kind=_kind(s.kind), at=at, container=_cut(s.container_name))
        for s, at in zip(items, _located(pairs, host, encoding, texts), strict=True)
        if at is not None
    )


# --- workspace edits ------------------------------------------------------------------


def _units(r: lsp.Range) -> Range:
    return Range(Position(r.start.line, r.start.character), Position(r.end.line, r.end.character))


def _file(uri: str, host: HostId) -> Location:
    if (location := location_of(uri, host)) is None:
        raise ValueError(f"not a file URI: {uri[:80]!r}")
    return location


def _exists(options: lsp.CreateFileOptions | lsp.RenameFileOptions | None) -> IfExists:
    if options is not None and options.overwrite:
        return IfExists.OVERWRITE
    return IfExists.SKIP if options is not None and options.ignore_if_exists else IfExists.FAIL


def _file_edit(
    uri: str,
    version: int | None,
    edits: Iterable[lsp.TextEdit | lsp.AnnotatedTextEdit | lsp.SnippetTextEdit],
    host: HostId,
    encoding: PositionEncoding,
) -> TextFileEdit:
    return TextFileEdit(
        location=_file(uri, host),
        version=version,
        edits=tuple(
            TextEdit(_units(e.range), _plain(e.snippet.value) if isinstance(e, lsp.SnippetTextEdit) else e.new_text)
            for e in edits
        ),
        units=encoding,
    )


def _operation(
    change: lsp.TextDocumentEdit | lsp.CreateFile | lsp.RenameFile | lsp.DeleteFile,
    host: HostId,
    encoding: PositionEncoding,
) -> FileOperation:
    match change:
        case lsp.TextDocumentEdit():
            return _file_edit(change.text_document.uri, change.text_document.version, change.edits, host, encoding)
        case lsp.CreateFile():
            return CreateFile(location=_file(change.uri, host), exists=_exists(change.options))
        case lsp.RenameFile():
            return RenameFile(
                source=_file(change.old_uri, host), target=_file(change.new_uri, host), exists=_exists(change.options)
            )
        case lsp.DeleteFile():
            options = change.options or lsp.DeleteFileOptions()
            return DeleteFile(
                location=_file(change.uri, host),
                recursive=bool(options.recursive),
                ignore_if_missing=bool(options.ignore_if_not_exists),
            )


def workspace_edit(edit: lsp.WorkspaceEdit, host: HostId, encoding: PositionEncoding) -> WorkspaceEdit | None:
    try:
        if edit.document_changes is not None:
            operations = [_operation(c, host, encoding) for c in edit.document_changes]
        else:
            operations = [_file_edit(uri, None, edits, host, encoding) for uri, edits in (edit.changes or {}).items()]
        return WorkspaceEdit(tuple(operations)) if operations else None
    except ValueError:
        return None


# --- completion -----------------------------------------------------------------------

_NAME = re.compile(r"[0-9]+|[_A-Za-z][_A-Za-z0-9]*")
_SNIPPET_DEPTH = 32


def _plain(snippet: str) -> str:
    """A snippet's text with every tabstop and variable at its placeholder,
    default or first choice, else empty. Raises ValueError if malformed."""
    text, _ = _snippet(snippet, 0, 0)
    return text


def _snippet(s: str, i: int, depth: int) -> tuple[str, int]:
    """``s`` from ``i`` up to the ``}`` closing a placeholder (depth > 0), or
    its end; returns the text and the index of that ``}``."""
    if depth > _SNIPPET_DEPTH:
        raise ValueError("snippet nested too deeply")
    out: list[str] = []
    while i < len(s):
        c = s[i]
        if c == "\\" and s[i + 1 : i + 2] in ("$", "}", "\\"):
            out.append(s[i + 1])
            i += 2
        elif c == "}" and depth:
            return "".join(out), i
        elif c == "$" and (name := _NAME.match(s, i + 1)):
            i = name.end()  # $1, $0, $VAR
        elif c == "$" and s.startswith("{", i + 1):
            if not (name := _NAME.match(s, i + 2)) or name.end() >= len(s):
                raise ValueError("bad snippet ${")
            i, mark = name.end(), s[name.end()]
            if mark == "}":
                i += 1
            elif mark == ":":
                inner, i = _snippet(s, i + 1, depth + 1)
                out.append(inner)
                i += 1
            elif mark == "|" and name.group().isdigit():
                choice, i = _choice(s, i + 1)
                out.append(choice)
            else:
                raise ValueError(f"unsupported snippet ${{...{mark}")
        else:
            out.append(c)
            i += 1
    if depth:
        raise ValueError("unclosed snippet placeholder")
    return "".join(out), i


def _choice(s: str, i: int) -> tuple[str, int]:
    """The first option of a choice starting at ``i``, and the index after
    its closing ``|}``."""
    options: list[str] = [""]
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in ",|\\$}":
            options[-1] += s[i + 1]
            i += 2
        elif c == "|" and s.startswith("}", i + 1):
            return options[0], i + 2
        elif c == ",":
            options.append("")
            i += 1
        else:
            options[-1] += c
            i += 1
    raise ValueError("unclosed snippet choice")


def _word_start(text: Text, position: Position) -> Position:
    line = text.line(position.line)
    col = position.col
    while col > 0 and (line[col - 1].isalnum() or line[col - 1] == "_"):
        col -= 1
    return Position(position.line, col)


def _overlap(edits: Sequence[TextEdit]) -> bool:
    """Whether a batch of ``edits``, sorted by start, breaks TextEdit's
    no-overlap rule."""
    reach: Position | None = None  # furthest end of a non-empty edit starting earlier
    for start, group in groupby(edits, key=lambda e: e.range.start):
        filled = [e for e in group if not e.range.empty]
        if len(filled) > 1 or (reach is not None and reach > start):
            return True
        for e in filled:
            reach = e.range.end if reach is None else max(reach, e.range.end)
    return False


def _sorted(edits: Iterable[TextEdit]) -> list[TextEdit]:
    return sorted(edits, key=lambda e: e.range.start)


def completion(
    result: lsp.CompletionList | Sequence[lsp.CompletionItem] | None,
    text: Text,
    encoding: PositionEncoding,
    position: Position,
) -> CompletionList:
    if isinstance(result, lsp.CompletionList):
        items, defaults, incomplete = result.items, result.item_defaults, result.is_incomplete
    else:
        items, defaults, incomplete = result or (), None, False
    converted = (completion_item(i, text, encoding, position, defaults) for i in items[:COMPLETION_ITEMS])
    return CompletionList(tuple(c for c in converted if c is not None), incomplete)


def completion_item(
    item: lsp.CompletionItem,
    text: Text,
    encoding: PositionEncoding,
    position: Position,
    defaults: lsp.CompletionItemDefaults | None = None,
) -> CompletionItem | None:
    if not item.label:
        return None
    edit = item.text_edit
    default_range = defaults.edit_range if defaults is not None else None
    if isinstance(edit, lsp.TextEdit):
        main, new = edit.range, edit.new_text
    elif isinstance(edit, lsp.InsertReplaceEdit):
        main, new = edit.insert, edit.new_text
    elif default_range is not None:
        main = default_range.insert if isinstance(default_range, lsp.EditRangeWithInsertReplace) else default_range
        new = item.text_edit_text or item.insert_text or item.label
    else:
        main, new = None, item.insert_text or item.label
    form = item.insert_text_format or (defaults.insert_text_format if defaults is not None else None)
    if form == lsp.InsertTextFormat.Snippet:
        try:
            new = _plain(new)
        except ValueError:
            new = item.label
    extra = list(item.additional_text_edits or ())
    spans = _spans(text, encoding, [*([main] if main is not None else []), *(e.range for e in extra)])
    if main is not None:
        span = spans.pop(0)
        if span is None or span.end != position or span.start.line != position.line:
            return None
    else:
        span = Range(_word_start(text, position), position)
    try:
        edits = [TextEdit(s, e.new_text) for s, e in zip(spans, extra, strict=True) if s is not None]
        main_edit = TextEdit(span, new)
    except ValueError:
        return None
    if len(edits) != len(extra) or _overlap(_sorted([main_edit, *edits])):
        return None
    details = item.label_details
    detail = " ".join(d for d in (item.detail, details and details.detail, details and details.description) if d)
    documentation = item.documentation
    data = item
    if item.data is None and defaults is not None and defaults.data is not None:
        data = attrs.evolve(item, data=defaults.data)
    return CompletionItem(
        label=item.label[:LABEL],
        edit=main_edit,
        kind=_ITEM_KINDS.get(item.kind) if item.kind is not None else None,
        detail=_cut(detail),
        filter_text=_cut(item.filter_text),
        sort_text=_cut(item.sort_text),
        extra_edits=tuple(edits),
        doc=(
            None
            if documentation is None
            else _cut_doc(documentation)
            if isinstance(documentation, str)
            else doc(documentation)
        ),
        deprecated=bool(item.deprecated) or lsp.CompletionItemTag.Deprecated in (item.tags or ()),
        data=data,
    )


def _cut_doc(plain: str) -> Doc | None:
    """Completion documentation as a bare string is plain text."""
    return Doc(plain[:DOC]) if plain.strip() else None


# --- diagnostics, actions, edits ------------------------------------------------------


def diagnostics(
    items: Sequence[lsp.Diagnostic],
    text: Text | None,
    host: HostId,
    encoding: PositionEncoding,
    texts: Texts,
) -> tuple[Diagnostic, ...]:
    items = items[:DIAGNOSTICS_PER_FILE]
    out: list[Diagnostic] = []
    for d, span in zip(items, _spans(text, encoding, [d.range for d in items]), strict=True):
        if span is None:
            continue
        related = [(r.location.uri, r.location.range) for r in (d.related_information or ())[:RELATED]]
        out.append(
            Diagnostic(
                range=span,
                severity=Severity(d.severity) if d.severity in Severity else Severity.ERROR,
                message=d.message[:MESSAGE],
                source=_cut(d.source),
                code=_cut(str(d.code)) if d.code is not None else None,
                tags=frozenset(_TAGS[t] for t in d.tags or () if t in _TAGS),
                related=tuple(c for c in _located(related, host, encoding, texts) if c is not None),
                data=d,
            )
        )
    return tuple(out)


def _no_texts(_: Location) -> Text | None:
    return None


def _action_kind(value: str | None) -> CodeActionKind | None:
    try:
        return CodeActionKind(value) if value else None
    except ValueError:
        return None


def actions(
    items: Sequence[lsp.Command | lsp.CodeAction] | None,
    text: Text,
    host: HostId,
    encoding: PositionEncoding,
) -> tuple[CodeAction, ...]:
    out: list[CodeAction] = []
    for item in (items or ())[:CODE_ACTIONS]:
        if not item.title:
            continue
        if isinstance(item, lsp.Command):
            out.append(CodeAction(title=item.title[:LABEL], data=item))
            continue
        out.append(
            CodeAction(
                title=item.title[:LABEL],
                kind=_action_kind(item.kind),
                diagnostics=diagnostics(item.diagnostics or (), text, host, encoding, _no_texts),
                preferred=bool(item.is_preferred),
                disabled=_cut(item.disabled.reason, MESSAGE) if item.disabled is not None else None,
                data=item,
            )
        )
    return tuple(out)


def text_edits(edits: Sequence[lsp.TextEdit], text: Text, encoding: PositionEncoding) -> tuple[TextEdit, ...] | None:
    spans = _spans(text, encoding, [e.range for e in edits])
    try:
        converted = _sorted(TextEdit(s, e.new_text) for s, e in zip(spans, edits, strict=True) if s is not None)
    except ValueError:
        return None
    if len(converted) != len(edits) or _overlap(converted):
        return None
    return tuple(converted)
