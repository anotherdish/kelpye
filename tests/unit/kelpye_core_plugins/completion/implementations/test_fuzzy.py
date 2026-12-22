"""The completion Plugin's fuzzy matcher (fzy scoring, fzf extended syntax)."""

from __future__ import annotations

import itertools
import random
import time
from typing import Any

import pytest

from kelpye.interfaces.ui.prompt import Candidate
from kelpye_core_plugins.completion.implementations import fuzzy
from kelpye_core_plugins.completion.implementations.fuzzy import Kind, Ranker, parse, rank, score
from kelpye_core_plugins.completion.implementations.rows import render, runs


def cands(*labels: str) -> list[Candidate[Any]]:
    return [Candidate(label, i) for i, label in enumerate(labels)]


def labels(found: Any) -> list[str]:
    return [c.label for c in found]


# --- scoring ---------------------------------------------------------------------------


def test_subsequence_matches_and_others_do_not() -> None:
    assert score("amo", "app/models/order") is not None
    assert score("oma", "app/models/order") is None
    assert score("abcd", "abc") is None


def test_positions_prefer_boundaries_and_runs() -> None:
    assert score("amo", "app/models/order")[1] == (0, 4, 5)  # type: ignore[index]
    assert score("test", "tests/test_foo.py")[1] == (6, 7, 8, 9)  # type: ignore[index]
    assert score("fb", "FooBar")[1] == (0, 3)  # type: ignore[index]
    assert score("ab", "aXb ab")[1] == (4, 5)  # type: ignore[index]


@pytest.mark.parametrize(
    ("query", "better", "worse"),
    [
        ("fb", "foo/bar", "foobar"),  # after a path separator
        ("fb", "foo_bar", "foobar"),  # after a word separator
        ("fb", "FooBar", "foobar"),  # camelCase
        ("fb", "foo.bar", "foobar"),  # after a dot
        ("abc", "xabcx", "xaxbxcx"),  # consecutive
        ("abc", "abcxxxxx", "xxxxxabc"),  # a shorter leading gap
        ("abc", "abc", "abcd"),  # exact
        ("fb", "foo/bar", "foo-bar"),  # slash beats word
    ],
)
def test_bonuses_order_scores(query: str, better: str, worse: str) -> None:
    assert score(query, better)[0] > score(query, worse)[0]  # type: ignore[index]


def _reference(needle: str, hay: str) -> int | None:
    """fzy's score by trying every placement (small inputs only)."""
    best = None
    for pos in itertools.combinations(range(len(hay)), len(needle)):
        if any(hay[p] != c for p, c in zip(pos, needle, strict=True)):
            continue
        if len(needle) == len(hay):
            return fuzzy.SCORE_EXACT
        s = pos[0] * fuzzy.GAP_LEADING + fuzzy._bonus(hay, pos[0])
        for a, b in itertools.pairwise(pos):
            s += fuzzy.MATCH_CONSECUTIVE if b == a + 1 else fuzzy._bonus(hay, b) + fuzzy.GAP_INNER * (b - 1 - a)
        s += fuzzy.GAP_TRAILING * (len(hay) - 1 - pos[-1])
        best = s if best is None else max(best, s)
    return best


def _placement(needle: str, hay: str, pos: tuple[int, ...]) -> int:
    s = pos[0] * fuzzy.GAP_LEADING + fuzzy._bonus(hay, pos[0])
    for a, b in itertools.pairwise(pos):
        s += fuzzy.MATCH_CONSECUTIVE if b == a + 1 else fuzzy._bonus(hay, b) + fuzzy.GAP_INNER * (b - 1 - a)
    return s + fuzzy.GAP_TRAILING * (len(hay) - 1 - pos[-1])


def test_the_dynamic_program_finds_the_best_placement() -> None:
    rng = random.Random(7)
    for _ in range(400):
        hay = "".join(rng.choice("ab/_.A") for _ in range(rng.randint(1, 10)))
        needle = "".join(rng.choice("ab") for _ in range(rng.randint(1, 4)))
        got = fuzzy._fuzzy(needle, hay, hay, True)
        want = _reference(needle, hay)
        assert (got[0] if got else None) == want, (needle, hay)
        if got and got[0] != fuzzy.SCORE_EXACT:
            assert "".join(hay[p] for p in got[1]) == needle
            assert _placement(needle, hay, got[1]) == got[0]


def test_smart_case() -> None:
    assert score("foo", "FOO") is not None
    assert score("Foo", "foo") is None
    assert score("Foo", "xFoo") is not None
    assert parse("aB").ignore_case is False


def test_unicode() -> None:
    assert score("über", "Übermensch") is not None
    assert score("ü", "Über")[1] == (0,)  # type: ignore[index]
    # A character whose lowercase is two code points keeps positions aligned.
    assert score("x", "İx")[1] == (1,)  # type: ignore[index]
    assert score("日本", "にほん/日本語")[1] == (4, 5)  # type: ignore[index]


# --- extended syntax -------------------------------------------------------------------


def test_parse() -> None:
    q = parse(r"foo 'bar ^baz qux$ ^e$ !x !^y !z$ a\ b")
    assert [(t.text, t.kind, t.negate) for t in q.terms] == [
        ("foo", Kind.FUZZY, False),
        ("bar", Kind.EXACT, False),
        ("baz", Kind.PREFIX, False),
        ("qux", Kind.SUFFIX, False),
        ("e", Kind.EQUAL, False),
        ("x", Kind.EXACT, True),
        ("y", Kind.PREFIX, True),
        ("z", Kind.SUFFIX, True),
        ("a b", Kind.FUZZY, False),
    ]
    assert parse("! ^ ' $").terms == ()


def test_exact_term_is_a_substring() -> None:
    assert score("'mod", "app/models")[1] == (4, 5, 6)  # type: ignore[index]
    assert score("'mdl", "app/models") is None


def test_prefix_suffix_and_equal() -> None:
    assert score("^app", "app/x")[1] == (0, 1, 2)  # type: ignore[index]
    assert score("^app", "x/app") is None
    assert score("py$", "a.py")[1] == (2, 3)  # type: ignore[index]
    assert score("py$", "a.pyc") is None
    assert score("^ab$", "ab") is not None
    assert score("^ab$", "abc") is None


def test_negation() -> None:
    assert score("!test", "src/main.py") == (0, ())
    assert score("!test", "tests/x.py") is None
    assert score("!^src", "lib/src.py") is not None
    assert score("!^src", "src/lib.py") is None
    assert score("!py$", "a.pyc") is not None
    assert score("!py$", "a.py") is None


def test_space_is_and_and_positions_are_the_union() -> None:
    assert score("foo bar", "bar/foo")[1] == (0, 1, 2, 4, 5, 6)  # type: ignore[index]
    assert score("foo baz", "bar/foo") is None
    assert score(r"a\ b", "a b")[1] == (0, 1, 2)  # type: ignore[index]
    assert score(r"a\ b", "ab") is None


# --- ranking ---------------------------------------------------------------------------


def test_rank_orders_by_score_then_length_then_original_order() -> None:
    found = rank("fb", cands("xfxxxxb", "foo/bar", "fb", "foo_bar", "foo_bar"), 10)
    assert labels(found) == ["fb", "foo/bar", "foo_bar", "foo_bar", "xfxxxxb"]
    assert [c.value for c in found[2:4]] == [3, 4]


def test_rank_keeps_values_and_sets_positions() -> None:
    pool = cands("alpha", "beta")
    found = rank("ba", pool, 10)
    assert labels(found) == ["beta"]
    assert found[0].value is pool[1].value
    assert found[0].positions == (0, 3)


def test_rank_returns_at_most_limit() -> None:
    assert len(rank("a", cands(*(f"a{i}" for i in range(50))), 7)) == 7


def test_empty_query_passes_through() -> None:
    pool = cands("b", "a")
    assert rank("", pool, 10) == pool
    assert rank("   ", pool, 1) == pool[:1]


def test_negation_only_keeps_the_original_order() -> None:
    found = rank("!test", cands("z", "test_a", "a"), 10)
    assert labels(found) == ["z", "a"]
    assert all(c.positions == () for c in found)


def test_ranker_narrows_and_stays_correct() -> None:
    pool = cands("abc", "axbxc", "bca", "cab")
    r = Ranker()
    for q in ["a", "ab", "abc", "ab", "abC", "a !x", "'ab", "^ab", "c$", "a"]:
        assert labels(r(q, pool, 10)) == labels(rank(q, pool, 10)), q
    pool.append(Candidate("abcabc", 9))  # a pool that grows (a streaming source)
    assert labels(r("abc", pool, 10)) == labels(rank("abc", pool, 10))
    other = cands("ab")
    assert labels(r("abc", other, 10)) == []


def described(*rows: tuple[str, str]) -> list[Candidate[Any]]:
    return [Candidate(label, i, detail, match_detail=True) for i, (label, detail) in enumerate(rows)]


def test_detail_matches_rank_below_label_matches() -> None:
    pool = described(("quit", "Save the disk"), ("buffer-write", "To disk"), ("save-disk", ""), ("other", "Nothing"))
    assert labels(rank("save disk", pool, 10)) == ["save-disk", "quit"]
    assert labels(rank("disk", pool, 10)) == ["save-disk", "quit", "buffer-write"]
    # Terms split between label and detail beat terms all in the detail.
    pool = described(("quit", "Write a buffer to disk"), ("buffer-save", "Write it to disk"), ("buffer-disk", ""))
    assert labels(rank("buffer disk", pool, 10)) == ["buffer-disk", "buffer-save", "quit"]


def test_detail_matches_only_with_the_flag() -> None:
    assert rank("disk", [Candidate("quit", 0, "Write to disk")], 10) == []


@pytest.mark.parametrize(
    ("query", "matches"),
    [
        ("over", True),  # the start of a word
        ("OVER", False),  # smart case
        ("write", False),  # inside a word
        ("ovw", False),  # a subsequence
        ("'write", True),
        ("^over", False),  # anchors are about the label
        ("file$", False),
        ("^x$", True),
        ("!write", False),
        ("!^over", True),
        ("!file$", True),
        ("x !zzz", True),
    ],
)
def test_terms_in_a_detail(query: str, matches: bool) -> None:
    assert bool(rank(query, described(("x", "overwrites a file")), 10)) is matches


def test_detail_positions() -> None:
    (c,) = rank("x file", described(("x", "\u0130 a File")), 10)
    assert (c.positions, c.detail_positions) == ((0,), (4, 5, 6, 7))


def test_ranker_narrows_details_correctly() -> None:
    pool = described(("bfr", ""), ("x", "the buffer"), ("y", "xabc abcd"), ("z", "xabc"), ("abc", "buffer"))
    r = Ranker()
    for q in ["b", "bfr", "buffer", "bu", "abc", "'abc", "abcd", "abc", "abc !buf", "x", "x buf", "buf"]:
        assert list(r(q, pool, 10)) == list(rank(q, pool, 10)), q
    pool.append(Candidate("w", 9, "buf", match_detail=True))
    assert list(r("buf", pool, 10)) == list(rank("buf", pool, 10))


def test_literal_mode() -> None:
    """Literal: the whole query is one subsequence, operators and spaces included."""
    assert score("!im", "!important", literal=True) is not None
    assert score("!im", "!important") is None  # extended syntax: does not contain "im"
    assert score("a b", "a_b", literal=True) is None
    assert score("a b", "a xb", literal=True) is not None
    assert score("'x", "'x'", literal=True) is not None
    assert score("Ab", "abc", literal=True) is None and score("ab", "Abc", literal=True) is not None  # smart case
    q = parse("^x$", literal=True)
    assert [(t.text, t.kind) for t in q.terms] == [("^x$", Kind.FUZZY)]
    assert fuzzy.match(q, "a^bx$") is not None and fuzzy.match(q, "x") is None


def test_narrows() -> None:
    assert fuzzy.narrows(parse("abc"), parse("ab"))
    assert fuzzy.narrows(parse("ab$"), parse("ab"))
    assert fuzzy.narrows(parse("ab x"), parse("ab"))
    assert not fuzzy.narrows(parse("buffer"), parse("bfr"))
    assert not fuzzy.narrows(parse("'abc"), parse("abc"))
    assert not fuzzy.narrows(parse("ab$"), parse("abc$"))
    assert not fuzzy.narrows(parse("!abc"), parse("!ab"))
    assert not fuzzy.narrows(parse("abC"), parse("ab"))


def test_ten_thousand_candidates_rank_quickly() -> None:
    """A generous bound; on a laptop the slowest one-character query over
    10k path-like labels (about 50 characters) takes ~20ms."""
    rng = random.Random(1)
    words = ["src", "tests", "kelpye", "core", "plugins", "completion", "fuzzy", "view", "buffer", "Layout",
             "__init__", "keymap", "evil", "editing", "README", "docs", "adr", "proto", "native", "desktop"]
    pool = cands(*("/".join(rng.choice(words) for _ in range(rng.randint(2, 6))) + rng.choice([".py", ".md", ".rs"])
                   for _ in range(10_000)))
    r = Ranker()
    worst = 0.0
    for q in ["s", "sr", "src", "src/", "src/fu", "src/fuzzy", "e", "ev", "evil py$", "!test"]:
        t = time.perf_counter()
        r(q, pool, 200)
        worst = max(worst, time.perf_counter() - t)
    assert worst < 0.5


# --- the candidate list ---------------------------------------------------------------


def test_runs() -> None:
    assert runs((0, 1, 2, 5, 7, 8)) == [(0, 3), (5, 6), (7, 9)]
    assert runs(()) == []


def test_render_reports_its_window() -> None:
    text, row, start = render([f"c{i}" for i in range(20)], [""] * 20, 15, 10)
    assert (row, start) == (9, 6)
    assert text.splitlines()[0] == "c6"
