"""Syntax highlighting with real Grammars (``released``: python and rust
from the release, conftest.py): the native Syntax Document as Python sees
it, and the ``syntax`` Plugin's ViewDecorator. Queries come from the tests,
so nothing depends on where shipped queries come from.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from kelpye import _native
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.syntax.interfaces import ENABLED, LANGUAGES
from kelpye.interfaces.text.selection import SelectionSet
from kelpye_core_plugins.syntax.interfaces.highlight import MAX_FILE_BYTES, PARSE_BUDGET_MS, Highlighting, SyntaxParsed
from kelpye_core_plugins.syntax.interfaces.commands import (
    syntax_at_point_describe,
    syntax_grammars_install,
    syntax_grammars_show,
)
from tests.unit.interfaces.harness import async_test, core, view

QUERY = """
(identifier) @variable
(function_definition name: (identifier) @function)
["def" "return"] @keyword
"import" @keyword.control.import
(string) @string
(comment) @comment
"""

SOURCE = 'é = "ü"\ndef f():\n    return é  # c\n'


def runs(storage: _native.RopeStorage, query: _native.HighlightQuery, packed: bytes) -> list[tuple[str, str]]:
    """(text, capture name) of each run."""
    ints = memoryview(packed).cast("I").tolist()
    assert len(ints) % 5 == 0
    names = query.capture_names
    return [(storage.slice(Range(Position(sl, sc), Position(el, ec))), names[cap])
            for sl, sc, el, ec, cap in zip(*[iter(ints)] * 5, strict=True)]


@pytest.fixture
def engine(released: Path, grammar_env: Path) -> Iterator[_native.SyntaxEngine]:
    e = _native.SyntaxEngine()
    yield e
    e.close()


def opened(engine: _native.SyntaxEngine, text: str = SOURCE, *, budget_ms: int = 5000, max_bytes: int = 1 << 20,
           query: str = QUERY) -> tuple[_native.RopeStorage, _native.HighlightQuery, _native.SyntaxDocument]:
    storage = _native.RopeStorage(text)
    q = engine.compile(_native.GrammarStore().loader(), "python", query)
    return storage, q, engine.open(storage.shared_text(), q, max_bytes=max_bytes, budget_ms=budget_ms)


# --- the native Syntax Document ---------------------------------------------------------------


def test_runs_are_in_code_points_and_follow_edits(engine: _native.SyntaxEngine) -> None:
    storage, q, doc = opened(engine)
    revision, tree_revision, packed = doc.highlights(0, 2)
    assert (revision, tree_revision) == (0, 0)
    assert runs(storage, q, packed) == [
        ("é", "variable"), ('"ü"', "string"),
        ("def", "keyword"), ("f", "function"),
        ("return", "keyword"), ("é", "variable"), ("# c", "comment"),
    ]
    storage.apply((TextEdit(Range(Position(0, 0), Position(0, 0)), "import os\n"),))
    revision, tree_revision, packed = doc.highlights(0, 0)
    assert (revision, tree_revision) == (1, 1)
    assert runs(storage, q, packed) == [("import", "keyword.control.import"), ("os", "variable")]


def test_captures_at_lists_every_capture_lowest_first(engine: _native.SyntaxEngine) -> None:
    """Each with the pattern that made it and the row that pattern starts at."""
    _, q, doc = opened(engine)
    names = q.capture_names
    at = doc.captures_at(1, 4)
    assert [names[c] for c, _ in at] == ["variable", "function"]
    assert [q.pattern_rows[p] for _, p in at] == [1, 2]  # QUERY starts with a blank line
    assert doc.captures_at(99, 0) == ()


def test_a_parse_past_the_budget_lands_on_a_worker(engine: _native.SyntaxEngine) -> None:
    _, _, doc = opened(engine, SOURCE * 2000, budget_ms=0)
    _, tree_revision, packed = doc.highlights(0, 10)
    assert (tree_revision, packed) == (None, b"")
    deadline = time.monotonic() + 30
    while doc.id not in engine.wait_parsed(1):
        assert time.monotonic() < deadline, "the worker parse never landed"
    assert doc.highlights(0, 10)[1] == 0
    assert doc.status()[3] == "parsed"


def test_parsing_never_holds_the_gil(engine: _native.SyntaxEngine) -> None:
    """Python threads keep running while a large text parses."""
    _, _, doc = opened(engine, SOURCE * 50_000, max_bytes=4 << 20)  # 1.9 MB
    ticks = 0
    done = threading.Event()

    def tick() -> None:
        nonlocal ticks
        while not done.is_set():
            ticks += 1
            time.sleep(0)

    t = threading.Thread(target=tick)
    t.start()
    try:
        before = ticks
        doc.highlights(0, 10)
        assert ticks > before + 10
    finally:
        done.set()
        t.join()


def test_texts_over_max_bytes_are_not_parsed(engine: _native.SyntaxEngine) -> None:
    _, _, doc = opened(engine, max_bytes=5)
    assert doc.highlights(0, 2)[1:] == (None, b"")
    grammar, revision, tree_revision, state, length = doc.status()
    assert (grammar, revision, tree_revision, state, length) == ("python", 0, None, "too-large", len(SOURCE.encode()))


def test_query_errors_and_mismatched_queries(engine: _native.SyntaxEngine) -> None:
    load = _native.GrammarStore().loader()
    with pytest.raises(_native.QueryError) as info:
        engine.compile(load, "python", "(identifier) @v\n(no_such_node) @x")
    assert (info.value.kind, info.value.row) == ("node-type", 1)
    _, _, doc = opened(engine)
    with pytest.raises(ValueError):
        doc.set_query(engine.compile(load, "rust", "(identifier) @v"))
    lua = engine.compile(load, "python", '((identifier) @v (#lua-match? @v "^x"))')
    assert lua.disabled_patterns == ((0, 0, "lua-match?"),)


@pytest.mark.security
def test_positions_outside_the_text_never_raise_a_panic(engine: _native.SyntaxEngine) -> None:
    _, _, doc = opened(engine)
    assert doc.highlights(5, 2)[2] == b""
    assert doc.highlights(-3, 10**12)[2] != b""  # clamped to the text and to MAX_ROWS
    assert doc.captures_at(-1, -1) == ()
    assert doc.captures_at(10**12, 10**12) == ()


# --- the Plugin ---------------------------------------------------------------------------------


def highlighted(query: str = QUERY, **settings: Any) -> Callable[[UserApi], None]:
    def setup(api: UserApi) -> None:
        from kelpye_core_plugins.syntax import SyntaxPlugin

        api.enable(SyntaxPlugin)
        api.values.set(LANGUAGES, ("python",))
        for setting, value in settings.items():
            api.values.set({"enabled": ENABLED, "max_file_bytes": MAX_FILE_BYTES}[setting], value)
        api.service(Highlighting).contribute(api, "python", query, replace=True)  # whatever the base part is

    return setup


@async_test
async def test_a_python_buffer_is_drawn_with_its_captures_faces(released: Path, grammar_env: Path) -> None:
    async with core(highlighted()) as (api, _):
        v = view(api)
        v.show(api.buffers.create("a.py", text="import os\n" + SOURCE))
        hl = api.service(Highlighting)
        assert hl.grammar_for(v.buffer) == "python"
        spans = {(s.range, s.face) for s in hl.decorate(v, 0, 1)}
        assert (Range(Position(0, 0), Position(0, 6)), "keyword") in spans  # keyword.control.import, by prefix
        assert (Range(Position(1, 4), Position(1, 7)), "string") in spans


@async_test
async def test_describe_names_the_capture_face_and_query_part(released: Path, grammar_env: Path) -> None:
    async with core(highlighted()) as (api, _):
        v = view(api)
        v.show(api.buffers.create("a.py", text=SOURCE))
        got = api.service(Highlighting).describe(v, Position(1, 4))
        assert (got.grammar, got.state) == ("python", "parsed")
        assert [(c.capture, c.face.face if c.face else None, c.drawn) for c in got.captures] == [
            ("variable", "variable", False), ("function", "function", True)]
        assert got.query is not None
        assert [(p.origin, p.owner) for p in got.query.parts] == [("plugin", "user")]


@async_test
async def test_disabled_or_too_large_buffers_draw_nothing(released: Path, grammar_env: Path) -> None:
    for settings, state in (({"enabled": False}, "disabled"), ({"max_file_bytes": 4}, "too-large")):
        async with core(highlighted(**settings)) as (api, _):
            v = view(api)
            v.show(api.buffers.create("a.py", text=SOURCE))
            hl = api.service(Highlighting)
            assert hl.decorate(v, 0, 2) == []
            assert hl.describe(v, Position(0, 0)).state == state


@async_test
async def test_a_part_that_doesnt_compile_is_dropped_and_the_rest_used(released: Path, grammar_env: Path) -> None:
    def setup(api: UserApi) -> None:
        highlighted()(api)
        api.service(Highlighting).contribute(api, "python", "(no_such_node) @x")

    async with core(setup) as (api, _):
        composed = api.service(Highlighting).query("python")
        assert composed is not None
        assert len(composed.parts) == 1
        [dropped] = composed.dropped
        assert (dropped.kind, dropped.row, dropped.part.text) == ("node-type", 0, "(no_such_node) @x")


@async_test
async def test_describe_says_where_each_pattern_was_written(released: Path, grammar_env: Path) -> None:
    """Capture → face chain → query part and line, so a colour can be traced to the line that made it."""
    async with core(highlighted()) as (api, _):
        v = view(api)
        v.show(api.buffers.create("a.py", text=SOURCE))
        got = api.service(Highlighting).describe(v, Position(1, 4))
        function = got.captures[-1]
        assert function.part is not None and function.part.origin == "plugin"
        assert (function.row, function.source) == (2, "plugin user:3")  # QUERY starts with a blank line
        v.select(SelectionSet.cursor(Position(1, 4)))
        text = str(await api.commands.run(syntax_at_point_describe))
        assert "@function → face function" in text and "plugin user:3" in text and "built from" in text


@async_test
async def test_a_parse_past_the_budget_redraws_when_it_lands(released: Path, grammar_env: Path) -> None:
    def setup(api: UserApi) -> None:
        highlighted()(api)
        api.values.set(PARSE_BUDGET_MS, 0)

    async with core(setup) as (api, _):
        v = view(api)
        b = api.buffers.create("a.py", text=SOURCE)
        v.show(b)
        hl = api.service(Highlighting)
        assert hl.decorate(v, 0, 2) == []  # nothing parsed yet: the parse went to a worker
        deadline = time.monotonic() + 30
        while not any(isinstance(r.event, SyntaxParsed) and r.event.buffer == b.id for r in api.events.recent()):
            assert time.monotonic() < deadline, "no SyntaxParsed"
            await asyncio.sleep(0.01)
        assert hl.decorate(v, 0, 2) != []


@async_test
async def test_reinstalling_a_loaded_grammar_says_a_restart_is_needed(released: Path, grammar_env: Path) -> None:
    """Grammars are never unloaded, so a new library only takes effect after a restart (Q74)."""
    from kelpye_core_plugins.syntax.interfaces import Grammars

    async with core(highlighted()) as (api, _):
        assert api.service(Highlighting).query("python") is not None  # loads python
        state = api.service(Grammars)._state  # type: ignore[attr-defined]
        store = state.store()

        class Updated:
            """The real store, but its install reports a new python library."""

            def __getattr__(self, name: str) -> Any:
                return getattr(store, name)

            def install(self, names: Any, source: Any = None, *, require_embedded: bool = False) -> Any:
                src, trust, bundle, _ = store.install(names, source, require_embedded=require_embedded)
                return src, trust, bundle, (("python", "0" * 64),)

        state.store = lambda: Updated()
        said = str(await api.commands.run(syntax_grammars_install.with_args(names=("python",))))
        assert "Restart kelpye to use the new python" in said
        listing = str(await api.commands.run(syntax_grammars_show))
        assert "Restart kelpye to use the reinstalled python" in listing
        assert "python: installed" in listing and "restart needed" in listing
