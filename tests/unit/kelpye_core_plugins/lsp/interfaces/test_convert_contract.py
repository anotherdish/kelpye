"""LSP results to lang answers (lsp/interfaces/convert.py): code units,
every result shape, and the limits."""

from __future__ import annotations

from pathlib import PurePosixPath as P
from typing import Any, cast

import pytest
from lsprotocol import types as lsp

from kelpye._native import RopeStorage
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, Text, TextEdit
from kelpye_core_plugins.lang.interfaces.edits import (
    CreateFile,
    DeleteFile,
    IfExists,
    RenameFile,
    TextFileEdit,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeActionKind,
    CodeLocation,
    DiagnosticTag,
    Doc,
    ItemKind,
    Markup,
    Severity,
    SymbolKind,
)
from kelpye_core_plugins.lsp.interfaces import convert
from kelpye_core_plugins.lsp.interfaces.convert import (
    CODE_ACTIONS,
    COMPLETION_ITEMS,
    DIAGNOSTICS_PER_FILE,
    HOVER,
    LABEL,
    LOCATIONS,
    MESSAGE,
    RELATED,
    SYMBOL_DEPTH,
    SYMBOLS,
)

HOST = HostId("box")
U8, U16, U32 = PositionEncoding.UTF8, PositionEncoding.UTF16, PositionEncoding.UTF32
# "🙂" is 1 code point, 2 UTF-16 units, 4 UTF-8 units.
SOURCE = "a🙂b\nx🙂 fo\n"
UNITS = {U8: 4, U16: 2, U32: 1}


def text(s: str = SOURCE) -> Text:
    return RopeStorage(s).snapshot()


def at(path: str) -> Location:
    return Location(HOST, P(path))


def lr(sl: int, sc: int, el: int, ec: int) -> lsp.Range:
    return lsp.Range(lsp.Position(sl, sc), lsp.Position(el, ec))


def r(sl: int, sc: int, el: int, ec: int) -> Range:
    return Range(Position(sl, sc), Position(el, ec))


def after_smiley(enc: PositionEncoding) -> int:
    """The unit column just after line 0's "🙂"."""
    return 1 + UNITS[enc]


def no_texts(_: Location) -> Text | None:
    return None


# --- positions ------------------------------------------------------------------------


@pytest.mark.parametrize("enc", [U8, U16, U32])
def test_ranges_and_to_lsp_count_code_units(enc: PositionEncoding) -> None:
    t = text()
    end = after_smiley(enc)
    assert convert.ranges(t, enc, [lr(0, 1, 0, end), lr(1, 0, 1, end + 1)]) == [r(0, 1, 0, 2), r(1, 0, 1, 3)]
    assert convert.to_lsp(t, enc, [Position(0, 2), Position(1, 3)]) == [
        lsp.Position(0, end),
        lsp.Position(1, end + 1),
    ]


def test_ranges_are_forgiving_but_reject_inverted() -> None:
    t = text()
    assert convert.ranges(t, U16, [lr(0, 2, 0, 99)]) == [r(0, 1, 0, 3)]  # inside 🙂 rounds down
    with pytest.raises(ValueError):
        convert.ranges(t, U16, [lr(1, 2, 0, 0)])


def test_to_lsp_rejects_an_invalid_position() -> None:
    with pytest.raises(ValueError):
        convert.to_lsp(text(), U16, [Position(0, 9)])


# --- hover ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (lsp.MarkupContent(lsp.MarkupKind.PlainText, "plain"), Doc("plain", Markup.PLAIN)),
        (lsp.MarkupContent(lsp.MarkupKind.Markdown, "*md*"), Doc("*md*", Markup.MARKDOWN)),
        ("*bare*", Doc("*bare*", Markup.MARKDOWN)),
        (lsp.MarkedStringWithLanguage("go", "func f()"), Doc("```go\nfunc f()\n```", Markup.MARKDOWN)),
        (
            ["one", lsp.MarkedStringWithLanguage("py", "x = 1")],
            Doc("one\n\n```py\nx = 1\n```", Markup.MARKDOWN),
        ),
        ("", None),
        ([], None),
        (lsp.MarkupContent(lsp.MarkupKind.Markdown, ""), None),
    ],
)
def test_doc_shapes(value: convert.LspDoc, expected: Doc | None) -> None:
    assert convert.doc(value) == expected


def test_doc_is_cut_to_its_limit() -> None:
    got = convert.doc("x" * 50, limit=10)
    assert got is not None and len(got.text) <= 10


@pytest.mark.parametrize("enc", [U8, U16, U32])
def test_hover_converts_its_range(enc: PositionEncoding) -> None:
    got = convert.hover(lsp.Hover("hi", lr(0, 1, 0, after_smiley(enc))), text(), enc)
    assert got is not None and got.range == r(0, 1, 0, 2) and got.doc == Doc("hi", Markup.MARKDOWN)
    plain = convert.hover(lsp.Hover(lsp.MarkupContent(lsp.MarkupKind.PlainText, "p")), text(), enc)
    assert plain is not None and plain.range is None and plain.doc.markup is Markup.PLAIN


def test_hover_none_empty_and_limit() -> None:
    assert convert.hover(None, text(), U16) is None
    assert convert.hover(lsp.Hover([]), text(), U16) is None
    big = convert.hover(lsp.Hover("y" * (HOVER + 10)), text(), U16)
    assert big is not None and len(big.doc.text) <= HOVER


# --- locations ------------------------------------------------------------------------


def test_locations_every_shape_against_open_texts() -> None:
    a, b = at("/ws/a.py"), at("/elsewhere/b.py")
    texts = {a: text()}.get
    one = lsp.Location("file:///ws/a.py", lr(0, 0, 0, 3))
    assert convert.locations(one, HOST, U16, texts) == (CodeLocation(a, r(0, 0, 0, 2)),)
    many = [one, lsp.Location("file:///elsewhere/b.py", lr(2, 0, 2, 3))]
    # outside any root kept; no Text: units taken as code points
    assert convert.locations(many, HOST, U16, texts) == (
        CodeLocation(a, r(0, 0, 0, 2)),
        CodeLocation(b, r(2, 0, 2, 3)),
    )
    link = lsp.LocationLink(
        target_uri="file:///ws/a.py",
        target_range=lr(0, 0, 1, 0),
        target_selection_range=lr(0, 3, 0, 4),
    )
    assert convert.locations([link], HOST, U16, texts) == (CodeLocation(a, r(0, 2, 0, 3)),)


def test_locations_drop_non_file_and_bad_ranges() -> None:
    got = convert.locations(
        [
            lsp.Location("untitled:Untitled-1", lr(0, 0, 0, 1)),
            lsp.Location("file://otherhost/x.py", lr(0, 0, 0, 1)),
            lsp.Location("file:///ws/x.py", lr(3, 0, 1, 0)),
            lsp.Location("file:///ws/y.py", lr(0, 0, 0, 1)),
        ],
        HOST,
        U16,
        no_texts,
    )
    assert got == (CodeLocation(at("/ws/y.py"), r(0, 0, 0, 1)),)
    assert convert.locations(None, HOST, U16, no_texts) == ()


def test_locations_limit() -> None:
    many = [lsp.Location("file:///ws/a.py", lr(i, 0, i, 1)) for i in range(LOCATIONS + 5)]
    assert len(convert.locations(many, HOST, U16, no_texts)) == LOCATIONS


# --- symbols --------------------------------------------------------------------------


def test_document_symbols_are_hierarchical() -> None:
    t = text()
    child = lsp.DocumentSymbol("b", lsp.SymbolKind.Field, lr(0, 3, 0, 4), lr(0, 3, 0, 4))
    top = lsp.DocumentSymbol("A", lsp.SymbolKind.Class, lr(0, 0, 1, 0), lr(0, 0, 0, 1), detail="cls", children=[child])
    (got,) = convert.symbols([top], t, U16)
    assert (got.name, got.kind, got.range, got.name_range, got.detail) == (
        "A",
        SymbolKind.CLASS,
        r(0, 0, 1, 0),
        r(0, 0, 0, 1),
        "cls",
    )
    assert [(c.name, c.kind, c.range) for c in got.children] == [("b", SymbolKind.FIELD, r(0, 2, 0, 3))]


def test_symbol_information_is_flat_and_unknown_kind_is_variable() -> None:
    info = lsp.SymbolInformation(
        name="f",
        kind=cast(lsp.SymbolKind, 99),
        location=lsp.Location("file:///ws/a.py", lr(1, 0, 1, 3)),
        container_name="M",
    )
    (got,) = convert.symbols([info], text(), U16)
    assert got.kind is SymbolKind.VARIABLE and got.range == got.name_range == r(1, 0, 1, 2) and not got.children
    assert convert.symbols(None, text(), U16) == ()


def test_symbols_limits() -> None:
    deep = lsp.DocumentSymbol("leaf", lsp.SymbolKind.Variable, lr(0, 0, 0, 1), lr(0, 0, 0, 1))
    for i in range(SYMBOL_DEPTH + 5):
        deep = lsp.DocumentSymbol(f"n{i}", lsp.SymbolKind.Variable, lr(0, 0, 0, 1), lr(0, 0, 0, 1), children=[deep])
    (top,) = convert.symbols([deep], text(), U32)
    depth = 1
    while top.children:
        (top,) = top.children
        depth += 1
    assert depth == SYMBOL_DEPTH
    flat = [
        lsp.DocumentSymbol(f"s{i}", lsp.SymbolKind.Variable, lr(0, 0, 0, 1), lr(0, 0, 0, 1)) for i in range(SYMBOLS)
    ]
    nested = lsp.DocumentSymbol("p", lsp.SymbolKind.Module, lr(0, 0, 0, 1), lr(0, 0, 0, 1), children=flat)
    (parent,) = convert.symbols([nested], text(), U32)
    assert 1 + len(parent.children) == SYMBOLS


def test_workspace_symbols() -> None:
    a = at("/ws/a.py")
    got = convert.workspace_symbols(
        [
            lsp.WorkspaceSymbol(lsp.LocationUriOnly("file:///ws/a.py"), "W", lsp.SymbolKind.Struct, container_name="p"),
            lsp.WorkspaceSymbol(lsp.Location("file:///ws/a.py", lr(0, 1, 0, 3)), "V", lsp.SymbolKind.Function),
            lsp.WorkspaceSymbol(lsp.LocationUriOnly("untitled:1"), "X", lsp.SymbolKind.Function),
        ],
        HOST,
        U16,
        {a: text()}.get,
    )
    assert [(s.name, s.kind, s.at, s.container) for s in got] == [
        ("W", SymbolKind.STRUCT, CodeLocation(a, r(0, 0, 0, 0)), "p"),
        ("V", SymbolKind.FUNCTION, CodeLocation(a, r(0, 1, 0, 2)), None),
    ]


# --- workspace edits ------------------------------------------------------------------


def test_changes_keep_units() -> None:
    edit = lsp.WorkspaceEdit(changes={"file:///ws/a.py": [lsp.TextEdit(lr(0, 1, 0, 3), "Z")]})
    got = convert.workspace_edit(edit, HOST, U16)
    assert got is not None
    assert got.operations == (
        TextFileEdit(location=at("/ws/a.py"), version=None, edits=(TextEdit(r(0, 1, 0, 3), "Z"),), units=U16),
    )


def test_document_changes_win_and_carry_versions_and_file_operations() -> None:
    doc = "file:///ws/a.py"
    edit = lsp.WorkspaceEdit(
        changes={"file:///ws/ignored.py": [lsp.TextEdit(lr(0, 0, 0, 0), "no")]},
        document_changes=[
            lsp.TextDocumentEdit(
                lsp.OptionalVersionedTextDocumentIdentifier(doc, 7),
                [lsp.AnnotatedTextEdit("x", lr(0, 0, 0, 1), "A")],
            ),
            lsp.TextDocumentEdit(
                lsp.OptionalVersionedTextDocumentIdentifier(doc, None), [lsp.TextEdit(lr(1, 0, 1, 0), "B")]
            ),
            lsp.CreateFile("file:///ws/new.py", options=lsp.CreateFileOptions(ignore_if_exists=True)),
            lsp.CreateFile("file:///ws/o.py", options=lsp.CreateFileOptions(overwrite=True, ignore_if_exists=True)),
            lsp.RenameFile("file:///ws/o.py", "file:///ws/p.py"),
            lsp.RenameFile("file:///ws/p.py", "file:///ws/q.py", options=lsp.RenameFileOptions(overwrite=True)),
            lsp.DeleteFile("file:///ws/d", options=lsp.DeleteFileOptions(recursive=True, ignore_if_not_exists=True)),
        ],
    )
    got = convert.workspace_edit(edit, HOST, U8)
    assert got is not None
    assert got.operations == (
        TextFileEdit(location=at("/ws/a.py"), version=7, edits=(TextEdit(r(0, 0, 0, 1), "A"),), units=U8),
        TextFileEdit(location=at("/ws/a.py"), version=None, edits=(TextEdit(r(1, 0, 1, 0), "B"),), units=U8),
        CreateFile(location=at("/ws/new.py"), exists=IfExists.SKIP),
        CreateFile(location=at("/ws/o.py"), exists=IfExists.OVERWRITE),
        RenameFile(source=at("/ws/o.py"), target=at("/ws/p.py"), exists=IfExists.FAIL),
        RenameFile(source=at("/ws/p.py"), target=at("/ws/q.py"), exists=IfExists.OVERWRITE),
        DeleteFile(location=at("/ws/d"), recursive=True, ignore_if_missing=True),
    )


@pytest.mark.parametrize("bad", ["untitled:1", "file://otherhost/x", "https://example.com/x", "file:relative"])
def test_one_bad_uri_rejects_the_whole_edit(bad: str) -> None:
    ok = lsp.TextDocumentEdit(lsp.OptionalVersionedTextDocumentIdentifier("file:///ws/a.py", 1), [])
    for change in (
        lsp.TextDocumentEdit(lsp.OptionalVersionedTextDocumentIdentifier(bad, 1), [lsp.TextEdit(lr(0, 0, 0, 0), "x")]),
        lsp.CreateFile(bad),
        lsp.RenameFile("file:///ws/a.py", bad),
        lsp.DeleteFile(bad),
    ):
        assert convert.workspace_edit(lsp.WorkspaceEdit(document_changes=[ok, change]), HOST, U16) is None
    changes = {"file:///ws/a.py": [lsp.TextEdit(lr(0, 0, 0, 0), "x")], bad: [lsp.TextEdit(lr(0, 0, 0, 0), "x")]}
    assert convert.workspace_edit(lsp.WorkspaceEdit(changes=changes), HOST, U16) is None


def test_unconvertible_or_empty_edits_are_none() -> None:
    inverted = {"file:///ws/a.py": [lsp.TextEdit(lr(1, 0, 0, 0), "x")]}
    assert convert.workspace_edit(lsp.WorkspaceEdit(changes=inverted), HOST, U16) is None
    same = [lsp.RenameFile("file:///ws/a.py", "file:///ws/a.py")]
    assert convert.workspace_edit(lsp.WorkspaceEdit(document_changes=same), HOST, U16) is None
    assert convert.workspace_edit(lsp.WorkspaceEdit(), HOST, U16) is None


# --- completion -----------------------------------------------------------------------

LINE1 = "x🙂 fo"  # cursor at the end: Position(1, 5)
CURSOR = Position(1, 5)


def lsp_cursor(enc: PositionEncoding) -> int:
    return 1 + UNITS[enc] + 3


def complete(item: lsp.CompletionItem, enc: PositionEncoding = U16, **defaults: Any) -> Any:
    d = lsp.CompletionItemDefaults(**defaults) if defaults else None
    return convert.completion_item(item, text(), enc, CURSOR, d)


@pytest.mark.parametrize("enc", [U8, U16, U32])
def test_completion_edit_sources(enc: PositionEncoding) -> None:
    c = lsp_cursor(enc)
    word = r(1, 3, 1, 5)
    # 1. textEdit
    got = complete(lsp.CompletionItem("foo", text_edit=lsp.TextEdit(lr(1, c - 2, 1, c), "foo()")), enc)
    assert got.edit == TextEdit(word, "foo()")
    # 2. InsertReplaceEdit: the insert range
    ire = lsp.InsertReplaceEdit("foo", insert=lr(1, c - 1, 1, c), replace=lr(1, c - 2, 1, c))
    assert complete(lsp.CompletionItem("foo", text_edit=ire), enc).edit == TextEdit(r(1, 4, 1, 5), "foo")
    # 3. itemDefaults.editRange with textEditText / insertText / label
    rng = lr(1, c - 2, 1, c)
    assert complete(lsp.CompletionItem("l", text_edit_text="tet", insert_text="it"), enc, edit_range=rng).edit == (
        TextEdit(word, "tet")
    )
    assert complete(lsp.CompletionItem("l", insert_text="it"), enc, edit_range=rng).edit == TextEdit(word, "it")
    both = lsp.EditRangeWithInsertReplace(insert=lr(1, c - 1, 1, c), replace=rng)
    assert complete(lsp.CompletionItem("l"), enc, edit_range=both).edit == TextEdit(r(1, 4, 1, 5), "l")
    # 4. the word before the cursor
    assert complete(lsp.CompletionItem("foo", insert_text="food"), enc).edit == TextEdit(word, "food")
    assert complete(lsp.CompletionItem("foo"), enc).edit == TextEdit(word, "foo")


def test_completion_word_start_is_empty_after_a_non_word_char() -> None:
    got = convert.completion_item(lsp.CompletionItem("z"), text("a.\n"), U16, Position(0, 2))
    assert got is not None and got.edit == TextEdit(r(0, 2, 0, 2), "z")


@pytest.mark.parametrize(
    ("snippet", "plain"),
    [
        ("foo(${1:x}, ${2:y})$0", "foo(x, y)"),
        ("${1|a,b,c|} end", "a end"),
        ("f($1)", "f()"),
        ("${1:outer ${2:inner}}", "outer inner"),
        (r"cost \$5 \} \\", "cost $5 } \\"),
        ("${TM_FILENAME:file} $TM_SELECTED_TEXT.", "file ."),
        ("${1:unclosed", "lab"),
    ],
)
def test_snippets_are_stripped_to_plain_text(snippet: str, plain: str) -> None:
    item = lsp.CompletionItem("lab", insert_text=snippet, insert_text_format=lsp.InsertTextFormat.Snippet)
    assert complete(item).edit.text == plain
    by_default = lsp.CompletionItem("lab", insert_text=snippet)
    assert complete(by_default, insert_text_format=lsp.InsertTextFormat.Snippet).edit.text == plain
    assert complete(by_default).edit.text == snippet  # plain text format


@pytest.mark.parametrize(
    "rng",
    [lr(0, 0, 0, 1), lr(1, 0, 1, 3), lr(0, 5, 1, 7), lr(1, 0, 1, 1)],
    ids=["other-line", "not-ending-at-cursor", "multi-line", "inside-word"],
)
def test_completion_drops_edits_not_ending_at_the_cursor(rng: lsp.Range) -> None:
    assert complete(lsp.CompletionItem("foo", text_edit=lsp.TextEdit(rng, "foo"))) is None


def test_completion_extra_edits() -> None:
    c = lsp_cursor(U16)
    main = lsp.TextEdit(lr(1, c - 2, 1, c), "foo")
    imp = lsp.TextEdit(lr(0, 0, 0, 0), "import x\n")
    got = complete(lsp.CompletionItem("foo", text_edit=main, additional_text_edits=[imp]))
    assert got.extra_edits == (TextEdit(r(0, 0, 0, 0), "import x\n"),)
    over_main = lsp.TextEdit(lr(1, 0, 1, c - 1), "")
    assert complete(lsp.CompletionItem("foo", text_edit=main, additional_text_edits=[over_main])) is None
    a, b = lsp.TextEdit(lr(0, 0, 0, 3), ""), lsp.TextEdit(lr(0, 1, 0, 4), "")
    assert complete(lsp.CompletionItem("foo", text_edit=main, additional_text_edits=[a, b])) is None


def test_completion_item_fields() -> None:
    item = lsp.CompletionItem(
        "foo",
        kind=lsp.CompletionItemKind.Function,
        detail="func",
        label_details=lsp.CompletionItemLabelDetails(detail="(a int)", description="pkg"),
        documentation="plain doc",
        sort_text="1",
        filter_text="fo",
        tags=[lsp.CompletionItemTag.Deprecated],
    )
    got = complete(item, data={"k": 1})
    assert (got.label, got.kind, got.sort_text, got.filter_text, got.deprecated) == (
        "foo",
        ItemKind.FUNCTION,
        "1",
        "fo",
        True,
    )
    assert got.detail is not None and all(p in got.detail for p in ("func", "(a int)", "pkg"))
    assert got.doc == Doc("plain doc", Markup.PLAIN)
    assert isinstance(got.data, lsp.CompletionItem) and got.data.data == {"k": 1} and got.data.label == "foo"
    md = complete(
        lsp.CompletionItem("x", documentation=lsp.MarkupContent(lsp.MarkupKind.Markdown, "*m*"), deprecated=True)
    )
    assert md.doc == Doc("*m*", Markup.MARKDOWN) and md.deprecated
    assert complete(lsp.CompletionItem("")) is None
    assert len(complete(lsp.CompletionItem("L" * (LABEL + 9))).label) <= LABEL


def test_completion_list_shapes_and_limit() -> None:
    t = text()
    items = [lsp.CompletionItem(f"i{n}") for n in range(COMPLETION_ITEMS + 3)]
    got = convert.completion(items, t, U16, CURSOR)
    assert len(got.items) == COMPLETION_ITEMS and not got.incomplete
    listed = lsp.CompletionList(True, items=[lsp.CompletionItem("a"), lsp.CompletionItem("")])
    got = convert.completion(listed, t, U16, CURSOR)
    assert got.incomplete and [i.label for i in got.items] == ["a"]
    defaults = lsp.CompletionList(
        False,
        items=[lsp.CompletionItem("a")],
        item_defaults=lsp.CompletionItemDefaults(edit_range=lr(1, lsp_cursor(U16) - 1, 1, lsp_cursor(U16))),
    )
    assert convert.completion(defaults, t, U16, CURSOR).items[0].edit.range == r(1, 4, 1, 5)
    assert convert.completion(None, t, U16, CURSOR).items == ()


# --- diagnostics ----------------------------------------------------------------------


@pytest.mark.parametrize("enc", [U8, U16, U32])
def test_diagnostics(enc: PositionEncoding) -> None:
    other = at("/ws/b.py")
    related = [
        lsp.DiagnosticRelatedInformation(lsp.Location("file:///ws/b.py", lr(0, 0, 0, after_smiley(enc))), "r")
        for _ in range(RELATED + 3)
    ]
    raw = lsp.Diagnostic(
        lr(0, 1, 0, after_smiley(enc)),
        "msg",
        code=42,
        source="src",
        tags=[lsp.DiagnosticTag.Unnecessary, lsp.DiagnosticTag.Deprecated],
        related_information=related,
    )
    (got,) = convert.diagnostics([raw], text(), HOST, enc, {other: text()}.get)
    assert (got.range, got.severity, got.message, got.code, got.source) == (
        r(0, 1, 0, 2),
        Severity.ERROR,
        "msg",
        "42",
        "src",
    )
    assert got.tags == {DiagnosticTag.UNNECESSARY, DiagnosticTag.DEPRECATED}
    assert got.related == (CodeLocation(other, r(0, 0, 0, 2)),) * RELATED
    assert got.data is raw


def test_diagnostics_without_text_limits_and_severity() -> None:
    items = [lsp.Diagnostic(lr(5, 9, 5, 12), "m" * (MESSAGE + 5), severity=lsp.DiagnosticSeverity.Hint)] * (
        DIAGNOSTICS_PER_FILE + 2
    )
    got = convert.diagnostics(items, None, HOST, U16, no_texts)
    assert len(got) == DIAGNOSTICS_PER_FILE
    assert got[0].range == r(5, 9, 5, 12) and got[0].severity is Severity.HINT and len(got[0].message) <= MESSAGE
    assert convert.diagnostics([lsp.Diagnostic(lr(1, 0, 0, 0), "bad")], text(), HOST, U16, no_texts) == ()


# --- code actions ---------------------------------------------------------------------


def test_actions() -> None:
    cmd = lsp.Command("Run it", "x.run")
    act = lsp.CodeAction(
        "Fix",
        kind="quickfix.my",
        diagnostics=[lsp.Diagnostic(lr(0, 1, 0, 3), "d")],
        is_preferred=True,
        disabled=lsp.CodeActionDisabled("not now"),
    )
    odd = lsp.CodeAction("Odd", kind="not a kind!")
    got = convert.actions([cmd, act, odd, lsp.CodeAction("")], text(), HOST, U16)
    assert [(a.title, a.kind, a.preferred, a.disabled) for a in got] == [
        ("Run it", None, False, None),
        ("Fix", CodeActionKind("quickfix.my"), True, "not now"),
        ("Odd", None, False, None),
    ]
    assert got[0].data is cmd and got[1].data is act
    assert [d.range for d in got[1].diagnostics] == [r(0, 1, 0, 2)]
    many = [lsp.Command(f"c{i}", "x") for i in range(CODE_ACTIONS + 1)]
    assert len(convert.actions(many, text(), HOST, U16)) == CODE_ACTIONS
    assert convert.actions(None, text(), HOST, U16) == ()


# --- text edits -----------------------------------------------------------------------


def test_text_edits_sorted_and_overlap_rejected() -> None:
    t = text()
    got = convert.text_edits(
        [lsp.TextEdit(lr(1, 0, 1, 1), "B"), lsp.TextEdit(lr(0, 0, 0, 3), "A"), lsp.TextEdit(lr(0, 3, 0, 3), "+")],
        t,
        U16,
    )
    assert got == (TextEdit(r(0, 0, 0, 2), "A"), TextEdit(r(0, 2, 0, 2), "+"), TextEdit(r(1, 0, 1, 1), "B"))
    same_start = convert.text_edits([lsp.TextEdit(lr(0, 0, 0, 1), "R"), lsp.TextEdit(lr(0, 0, 0, 0), "I")], t, U32)
    assert same_start == (TextEdit(r(0, 0, 0, 1), "R"), TextEdit(r(0, 0, 0, 0), "I"))
    assert convert.text_edits([lsp.TextEdit(lr(0, 0, 0, 2), ""), lsp.TextEdit(lr(0, 1, 0, 3), "")], t, U32) is None
    assert convert.text_edits([lsp.TextEdit(lr(0, 0, 0, 3), ""), lsp.TextEdit(lr(0, 1, 0, 1), "x")], t, U32) is None
    assert convert.text_edits([lsp.TextEdit(lr(1, 0, 0, 0), "")], t, U32) is None
    assert convert.text_edits([], t, U32) == ()
