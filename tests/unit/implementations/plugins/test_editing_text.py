"""editing's pure motions, text objects and search (ADR 0016)."""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.core.implementations.storage.lines import LinesStorage
from kelpye_core_plugins.editing.implementations import search
from kelpye_core_plugins.editing.implementations.text import col_at, display_col, move, text_object, word_at
from kelpye.interfaces.plugins.editing import CannotMove, TextObject, Unit
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range, Text


def t(s: str) -> Text:
    return LinesStorage(text=s).snapshot()


@pytest.mark.parametrize(
    ("text", "at", "unit", "count", "want"),
    [
        ("foo bar.baz  qux", P(0, 0), Unit.WORD_START, 1, P(0, 4)),
        ("foo bar.baz  qux", P(0, 0), Unit.WORD_START, 2, P(0, 7)),
        ("foo bar.baz  qux", P(0, 0), Unit.BIG_WORD_START, 2, P(0, 13)),
        ("foo bar.baz  qux", P(0, 5), Unit.WORD_START, -1, P(0, 4)),
        ("foo bar.baz  qux", P(0, 4), Unit.WORD_START, -1, P(0, 0)),
        ("foo\n\nbar", P(0, 0), Unit.WORD_START, 1, P(1, 0)),  # an empty line is a word
        ("foo bar", P(0, 0), Unit.WORD_END, 1, P(0, 3)),
        ("foo bar", P(0, 3), Unit.WORD_END, 1, P(0, 7)),
        ("foo bar", P(0, 5), Unit.WORD_END, -1, P(0, 3)),
        ("日本語 テキスト", P(0, 0), Unit.WORD_START, 1, P(0, 4)),
        ("café_au lait", P(0, 0), Unit.WORD_START, 1, P(0, 8)),
        ("abc", P(0, 1), Unit.LINE_END, 1, P(0, 3)),
        ("  abc", P(0, 4), Unit.LINE_INDENT, 1, P(0, 2)),
        ("a\n\nb\nc\n\nd", P(0, 0), Unit.PARAGRAPH, 1, P(1, 0)),
        ("a\n\nb\nc\n\nd", P(2, 0), Unit.PARAGRAPH, 1, P(4, 0)),
        ("a\n\nb\nc\n\nd", P(5, 0), Unit.PARAGRAPH, -1, P(4, 0)),
        ("One. Two three. Four", P(0, 0), Unit.SENTENCE, 1, P(0, 5)),
        ("One. Two three. Four", P(0, 7), Unit.SENTENCE, -1, P(0, 5)),
        ("f(a, (b))", P(0, 0), Unit.BRACKET, 1, P(0, 8)),
        ("f(a, (b))", P(0, 8), Unit.BRACKET, 1, P(0, 1)),
        ("a,b,c", P(0, 0), Unit.FIND_CHAR, 2, P(0, 3)),
        ("a,b,c", P(0, 0), Unit.TILL_CHAR, 1, P(0, 0)),
        ("a,b,c", P(0, 4), Unit.FIND_CHAR, -1, P(0, 3)),
        ("ab\ncd", P(1, 2), Unit.BUFFER, -1, P(0, 0)),
    ],
)
def test_move(text: str, at: P, unit: Unit, count: int, want: P) -> None:
    if (unit, text, count) == (Unit.TILL_CHAR, "a,b,c", 1):
        with pytest.raises(CannotMove):  # already just before the ','
            move(t(text), at, unit, count, char=",")
        return
    assert move(t(text), at, unit, count, char="," if unit in (Unit.FIND_CHAR, Unit.TILL_CHAR) else None) == want


def test_move_line_keeps_a_goal_column_in_cells() -> None:
    text = t("中文x\nab\n\tz")
    assert move(text, P(0, 2), Unit.LINE, 1, goal=4) == P(1, 2)
    assert move(text, P(1, 2), Unit.LINE, 1, goal=4) == P(2, 0)  # inside the tab
    assert move(text, P(1, 2), Unit.LINE, 1, goal=8) == P(2, 1)


def test_cannot_move_past_the_edges() -> None:
    with pytest.raises(CannotMove):
        move(t("abc"), P(0, 3), Unit.CHAR, 1)
    with pytest.raises(CannotMove):
        move(t("abc"), P(0, 0), Unit.WORD_START, -1)


@given(st.text(alphabet="ab .\n_é中", max_size=40), st.integers(0, 50), st.sampled_from(list(Unit)),
       st.integers(-3, 3))
def test_move_always_gives_a_valid_position(s: str, off: int, unit: Unit, count: int) -> None:
    text = t(s)
    pos = text.position_at(min(off, len(s)))
    try:
        out = move(text, pos, unit, count, char="a")
    except CannotMove:
        return
    assert text.clamp(out) == out


@pytest.mark.parametrize(
    ("text", "at", "obj", "inner", "char", "want"),
    [
        ("foo bar baz", P(0, 5), TextObject.WORD, True, None, (P(0, 4), P(0, 7))),
        ("foo bar baz", P(0, 5), TextObject.WORD, False, None, (P(0, 4), P(0, 8))),
        ("foo bar", P(0, 5), TextObject.WORD, False, None, (P(0, 3), P(0, 7))),
        ('a "b c" d', P(0, 4), TextObject.QUOTE, True, '"', (P(0, 3), P(0, 6))),
        ('a "b c" d', P(0, 4), TextObject.QUOTE, False, '"', (P(0, 2), P(0, 8))),
        ("f(a, (b))", P(0, 6), TextObject.BRACKET, True, "(", (P(0, 6), P(0, 7))),
        ("f(a, (b))", P(0, 6), TextObject.BRACKET, False, "(", (P(0, 5), P(0, 8))),
        ("f(a, (b))", P(0, 3), TextObject.BRACKET, True, "(", (P(0, 2), P(0, 8))),
        ("x {\n  a\n}", P(1, 2), TextObject.BRACKET, True, "{", (P(1, 0), P(1, 3))),
        ("a\nb\n\nc", P(0, 0), TextObject.PARAGRAPH, True, None, (P(0, 0), P(2, 0))),
        ("a\nb\n\nc", P(0, 0), TextObject.PARAGRAPH, False, None, (P(0, 0), P(3, 0))),
        ("  ab", P(0, 3), TextObject.LINE, True, None, (P(0, 2), P(0, 4))),
    ],
)
def test_objects(text: str, at: P, obj: TextObject, inner: bool, char: str | None, want: tuple[P, P]) -> None:
    assert text_object(t(text), at, obj, inner=inner, char=char) == Range(*want)


def test_unbalanced_bracket_has_no_object() -> None:
    assert text_object(t("f(a"), P(0, 2), TextObject.BRACKET, inner=True, char="(") is None


def test_word_at_and_columns() -> None:
    assert word_at(t("  foo bar"), P(0, 0)) == Range(P(0, 2), P(0, 5))
    assert display_col("\tx中y", 3, 4) == 7
    assert col_at("\tx中y", 6, 4) == 2


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def test_search_smart_case_wrap_and_backward() -> None:
    text = t("Foo foo\nfoo")
    r = run(search.search(text, "foo", P(0, 0), backward=False, count=1, wrap=True, case="smart", timeout=1))
    assert r.range == Range(P(0, 0), P(0, 3)) or r.range == Range(P(0, 4), P(0, 7))
    r = run(search.search(text, "foo", P(1, 0), backward=False, count=1, wrap=True, case="sensitive", timeout=1))
    assert r.range == Range(P(0, 4), P(0, 7)) and r.wrapped
    r = run(search.search(text, "Foo", P(1, 0), backward=True, count=1, wrap=False, case="smart", timeout=1))
    assert r.range == Range(P(0, 0), P(0, 3))


def test_search_timeout_and_pattern_cap() -> None:
    text = t("a" * 5000 + "!")
    r = run(search.search(text, r"(a|aa)+$", P(0, 0), backward=False, count=1, wrap=True, case="sensitive",
                          timeout=0.01))
    assert r.timed_out and r.range is None
    with pytest.raises(ValueError):
        search.compile_pattern("x" * 2000, "smart")
    with pytest.raises(ValueError):
        search.compile_pattern("(", "smart")


def test_find_all_limit_and_astral_offsets() -> None:
    text = t("😀a😀a\na")
    found = run(search.find_all(text, "a", within=None, limit=2, case="smart", timeout=1))
    assert found.ranges == (Range(P(0, 1), P(0, 2)), Range(P(0, 3), P(0, 4))) and found.truncated


def test_replace_uses_python_templates() -> None:
    text = t("ab ab\nab")
    out = run(search.replace(text, r"(a)(b)", r"\2\1", lines=(0, 0), every=True, case="smart", limit=10, timeout=1))
    assert [e.text for e in out.edits] == ["ba", "ba"] and out.count == 2
