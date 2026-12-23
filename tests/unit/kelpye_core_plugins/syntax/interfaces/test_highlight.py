"""Syntax highlighting (kelpye_core_plugins/syntax/interfaces/highlight.py):
Captures to Faces, Highlight Query parts and their precedence, the
Settings, and the native surface's offline behaviour. Nothing here needs a
Grammar; parsing is tested in tests/integration/kelpye_core_plugins/syntax
and native/src/interfaces/syntax.rs.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye import _native
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent import AgentTool
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.style import Style
from kelpye_core_plugins.syntax.interfaces import GrammarError
from kelpye_core_plugins.syntax.interfaces.commands import syntax_at_point_describe
from kelpye_core_plugins.syntax.interfaces.highlight import (
    AGENT_DESCRIBE,
    CAPTURE_ROOTS,
    EXTENDS,
    FACES,
    MAX_FILE_BYTES,
    MAX_QUERY_BYTES,
    PARSE_BUDGET_MS,
    SETTINGS,
    Highlighting,
    QueryPart,
    compose,
    face_for_capture,
    user_part,
)
from tests.unit.interfaces.harness import async_test, core

ROOTS = ("comment", "keyword", "string", "number", "constant", "function", "type", "property", "module",
         "attribute", "tag", "variable", "operator", "punctuation", "markup", "diff")

def declared_of(*faces: str) -> Callable[[str], bool]:
    names = set(faces)
    return lambda f: f in names


@pytest.fixture(autouse=True)
def grammar_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The pack's default cache root, private under ``tmp_path``, so no test
    reads or writes the user's own."""
    root = tmp_path / "pack-root"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(root))
    monkeypatch.delenv("TREE_SITTER_LANGUAGE_PACK_MANIFEST_URL", raising=False)
    return root


def enable(api: UserApi) -> None:
    from kelpye_core_plugins.syntax import SyntaxPlugin

    api.enable(SyntaxPlugin)


# --- declarations -------------------------------------------------------------------------------


def test_names() -> None:
    assert (syntax_at_point_describe.name, AGENT_DESCRIBE) == ("syntax-at-point-describe", "agent-syntax-at-point-describe")


def test_settings() -> None:
    assert SETTINGS == (MAX_FILE_BYTES, PARSE_BUDGET_MS)
    assert (MAX_FILE_BYTES.read_at, MAX_FILE_BYTES.default) == ("buffer", 8 << 20)
    assert (PARSE_BUDGET_MS.read_at, PARSE_BUDGET_MS.default) == ("global", 20)
    for setting, bad in ((MAX_FILE_BYTES, -1), (MAX_FILE_BYTES, True), (PARSE_BUDGET_MS, 1001), (PARSE_BUDGET_MS, "20")):
        assert setting.validate is not None
        with pytest.raises(ValueError):
            setting.validate(bad)
    assert PARSE_BUDGET_MS.validate is not None and PARSE_BUDGET_MS.validate(0) == 0


def test_the_core_declares_the_syntax_roots() -> None:
    names = {s.name for s in vars(core_settings).values() if isinstance(s, Setting)}
    assert {f"face.{r}" for r in ROOTS} <= names


def test_capture_roots_are_the_core_roots_and_this_plugins_faces() -> None:
    assert set(ROOTS) <= CAPTURE_ROOTS
    assert {f.name.removeprefix("face.") for f in FACES} <= CAPTURE_ROOTS
    assert not {"conditional", "repeat", "include", "field", "parameter", "namespace", "text"} & CAPTURE_ROOTS


def test_extension_roots_have_faces_inheriting_a_core_root() -> None:
    for face in FACES:
        assert face.name.startswith("face.")
        assert isinstance(face.default, Style)
        assert face.default.inherit is not None and len(face.default.inherit) == 1
        assert face.default.inherit[0] in ROOTS, face.name
        assert (face.default.fg, face.default.bg) == (None, None), "a Plugin's face restyles through its root"


@async_test
async def test_the_plugin_declares_its_settings_and_faces_and_provides_highlighting() -> None:
    async with core(enable, attach=False) as (api, _):
        declared = {s.name for s in api.settings.declared()}
        assert {s.name for s in (*SETTINGS, *FACES)} <= declared
        assert isinstance(api.service(Highlighting), Highlighting)
        assert api.commands.get(syntax_at_point_describe.name) is not None
        tools = {t.name: t for t in api.extension_types(AgentTool)}
        assert tools[AGENT_DESCRIBE].read_only


# --- Captures to Faces ------------------------------------------------------------------------


@pytest.mark.parametrize(("capture", "declared", "face", "tried"), [
    ("keyword", ROOTS, "keyword", ("keyword",)),
    ("keyword.control.import", ROOTS, "keyword", ("keyword-control-import", "keyword-control", "keyword")),
    ("keyword.control.import", (*ROOTS, "keyword-control"), "keyword-control",
     ("keyword-control-import", "keyword-control")),
    ("keyword.control.import", (*ROOTS, "keyword-control-import"), "keyword-control-import",
     ("keyword-control-import",)),
    ("function.method.call", ROOTS, "function", ("function-method-call", "function-method", "function")),
    ("markup.heading.1", (*ROOTS, "markup-heading"), "markup-heading", ("markup-heading-1", "markup-heading")),
    ("boolean.true", (*ROOTS, "boolean"), "boolean", ("boolean-true", "boolean")),
])
def test_captures_take_the_longest_declared_prefix(
    capture: str, declared: tuple[str, ...], face: str, tried: tuple[str, ...]
) -> None:
    got = face_for_capture(capture, declared_of(*declared))
    assert got is not None
    assert (got.capture, got.face, got.tried) == (capture, face, tried)


@pytest.mark.parametrize("capture", [
    "spell", "nospell", "embedded",  # no declared prefix
    "conditional", "text.title", "field",  # legacy names: never translated
    "_private", "_keyword",  # private to the query
    "Keyword", "keyword_x", "keyword..x", "", "keyword.", ".keyword",  # not a Face name when dashed
])
def test_captures_with_no_declared_face_draw_nothing(capture: str) -> None:
    assert face_for_capture(capture, declared_of(*ROOTS, *(f.name.removeprefix("face.") for f in FACES))) is None


# --- query parts ------------------------------------------------------------------------------


def part(origin: Any, text: str, *, replace: bool = False, owner: str | None = None) -> QueryPart:
    return QueryPart("python", origin, text, replace=replace, owner=owner)


def test_parts_extend_unless_one_replaces() -> None:
    base, a, b, user = part("base", "(a)"), part("plugin", "(b)", owner="p"), part("plugin", "(c)", owner="q"), \
        part("user", "(d)")
    assert compose([base, a, b, user]) == (base, a, b, user)
    a_replaces = part("plugin", "(b)", replace=True, owner="p")
    assert compose([base, a_replaces, b, user]) == (a_replaces, b, user)
    user_replaces = part("user", "(d)", replace=True)
    assert compose([base, a, b, user_replaces]) == (user_replaces,)
    assert compose([]) == ()


def test_extends_modeline() -> None:
    for line in ("; extends", ";; extends", ";;;extends", ";  extends  "):
        assert EXTENDS.match(line), line
    for line in ("; extends this", "extends", "; inherits: c"):
        assert not EXTENDS.match(line), line


def test_a_user_file_replaces_unless_it_extends(tmp_path: Path) -> None:
    assert user_part(tmp_path, "python") is None
    path = tmp_path / "queries" / "python" / "highlights.scm"
    path.parent.mkdir(parents=True)
    path.write_text("(identifier) @variable\n")
    got = user_part(tmp_path, "python")
    assert got is not None
    assert (got.origin, got.replace, got.path, got.owner, got.grammar) == ("user", True, path, None, "python")
    path.write_text("; Python additions\n;; extends\n\n(identifier) @variable\n")
    got = user_part(tmp_path, "python")
    assert got is not None and got.replace is False
    path.write_text("(identifier) @variable\n; extends\n")  # only leading comment lines count
    got = user_part(tmp_path, "python")
    assert got is not None and got.replace is True


@pytest.mark.security
def test_user_files_are_named_by_grammar_and_bounded(tmp_path: Path) -> None:
    for bad in ("../python", "Python", "a/b", ""):
        with pytest.raises(ValueError):
            user_part(tmp_path, bad)
    path = tmp_path / "queries" / "python" / "highlights.scm"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"; " + b"x" * MAX_QUERY_BYTES)
    with pytest.raises(ValueError):
        user_part(tmp_path, "python")
    path.write_bytes(b"(identifier) @\xff\n")
    with pytest.raises(ValueError):
        user_part(tmp_path, "python")


@async_test
async def test_contributions_are_checked_and_leave_with_their_owner() -> None:
    def setup(api: UserApi) -> None:
        enable(api)

    async with core(setup, attach=False) as (api, _):
        hl = api.service(Highlighting)
        with pytest.raises(ValueError):
            hl.contribute(api, "../python", "(a) @b")
        with pytest.raises(ValueError):
            hl.contribute(api, "python", "x" * (MAX_QUERY_BYTES + 1))
        # Not installed, so there's no composed query even with a part.
        hl.contribute(api, "python", "(identifier) @variable")
        assert hl.query("python") is None


# --- the native surface, offline ---------------------------------------------------------------


def test_shared_text_follows_its_storage() -> None:
    from kelpye.interfaces.text.text import Position, Range, TextEdit

    storage = _native.RopeStorage("ab")
    shared = storage.shared_text()
    assert shared.revision == 0
    storage.apply((TextEdit(Range(Position(0, 0), Position(0, 0)), "x"),))
    assert shared.revision == 1
    storage.apply(())
    assert shared.revision == 1


def test_query_error_says_where() -> None:
    e = _native.QueryError("node-type", 2, 4, "no_such_node")
    assert (e.kind, e.row, e.column, e.reason) == ("node-type", 2, 4, "no_such_node")
    assert str(e) == "node-type at 3:5: no_such_node"
    assert isinstance(e, Exception)
    with pytest.raises(ValueError):
        _native.QueryError("bogus", 0, 0, "")  # type: ignore[arg-type]


def test_compiling_for_a_grammar_that_isnt_installed_never_downloads(grammar_root: Path) -> None:
    loader = _native.GrammarStore().loader()
    engine = _native.SyntaxEngine()
    try:
        for name, kind in (("python", "not-installed"), ("../x", "invalid-name"), ("not_a_grammar_xyz", "unknown")):
            with pytest.raises(GrammarError) as info:
                engine.compile(loader, name, "(identifier) @variable")
            assert info.value.kind == kind
        assert engine.wait_parsed(0) == []
        assert list(grammar_root.iterdir()) == []
    finally:
        engine.close()
    assert engine.wait_parsed(10) == []  # at once after close


def test_the_pack_detects_grammars_by_file_name() -> None:
    loader = _native.GrammarStore().loader()
    assert (loader.detect("a.py"), loader.detect("lib.rs"), loader.detect("README")) == ("python", "rust", None)


@async_test
async def test_describe_at_point_says_why_nothing_is_highlighted() -> None:
    def setup(api: UserApi) -> None:
        enable(api)

    async with core(setup) as (api, _):
        from kelpye.interfaces.text.text import Position
        from tests.unit.interfaces.harness import view

        v = view(api)
        got = api.service(Highlighting).describe(v, Position(0, 0))
        assert (got.grammar, got.state, got.captures, got.query) == (None, "no-grammar", (), None)
        text = await api.commands.run(syntax_at_point_describe)
        assert "no-grammar" in str(text)
