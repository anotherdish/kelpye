"""fzy-style fuzzy matching with fzf's extended query syntax.

Scoring follows the fzy algorithm (John Hawthorn, MIT; see NOTICE),
written here from its description: a query term matches a label when its
characters occur in order. Each matched character earns a bonus by what
precedes it in the label (a path separator, a word separator, a dot, or a
lower-to-upper camelCase step), a character right after the previous match
earns the consecutive bonus instead, and the gaps before, between and after
the matches cost a little. A dynamic program finds the best-scoring
placement; its positions are what gets highlighted. Scores are integers
(fzy's values times 1000), so ties are exact.

The query is split on spaces (``\\ `` is a literal space); every term must
match. Terms follow fzf's extended syntax:

    abc     fuzzy (subsequence)        !abc    does not contain ``abc``
    'abc    contains ``abc``            !^abc   does not start with ``abc``
    ^abc    starts with ``abc``         !abc$   does not end with ``abc``
    abc$    ends with ``abc``           ^abc$   is exactly ``abc``

Smart case: matching ignores case unless the query has an uppercase letter.
A label's score is the sum over its positive terms; its positions are the
union of theirs. Ranking orders by score, then shorter label, then the
original order.

A term that a ``match_detail`` candidate's label doesn't match may match its
detail instead: ``abc`` literally at the start of a word (a subsequence of a
sentence matches nearly anything), ``'abc`` anywhere. ``!abc`` also rejects a
detail containing it; ``^`` and ``$`` are about the label only. The fewer
terms a candidate needed its detail for, the higher it ranks, before score.

Performance: each term rejects non-matching labels with one C-level test
(a compiled regex for fuzzy terms, ``in``/``startswith``/``endswith`` for
the rest), only survivors are scored, the dynamic program visits only the
label positions holding a query character, and positions are recovered only
for the ``limit`` kept. ``Ranker`` additionally remembers the labels that
matched the previous query, so a query that only narrows it (typing more)
scans those instead of every candidate.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from kelpye.interfaces.ui.prompt import Candidate

# fzy's constants, times 1000.
GAP_LEADING = -5
GAP_TRAILING = -5
GAP_INNER = -10
MATCH_CONSECUTIVE = 1000
MATCH_SLASH = 900
MATCH_WORD = 800
MATCH_CAPITAL = 700
MATCH_DOT = 600
SCORE_EXACT = 10**9  # the whole label matched: always first
SCORE_LONG = -(10**9)  # labels past MAX_LABEL match but are not scored (as in fzy)
MAX_LABEL = 1024

_SLASHES = frozenset("/\\")
_WORD_SEPARATORS = frozenset("-_ ")


class Kind(Enum):
    FUZZY = "fuzzy"
    EXACT = "exact"  # substring
    PREFIX = "prefix"
    SUFFIX = "suffix"
    EQUAL = "equal"


@dataclass(frozen=True, slots=True)
class Term:
    text: str  # already lowered when matching ignores case
    kind: Kind
    negate: bool = False


@dataclass(frozen=True, slots=True)
class Query:
    terms: tuple[Term, ...]
    ignore_case: bool

    @property
    def positive(self) -> tuple[Term, ...]:
        return tuple(t for t in self.terms if not t.negate)


def _lower(s: str) -> str:
    """``s`` lowered, keeping one code point per code point so positions
    stay valid (a character whose lowercase is longer is left as it is)."""
    low = s.lower()
    if len(low) == len(s):
        return low
    return "".join(c if len(lc := c.lower()) != 1 else lc for c in s)


def _split(query: str) -> list[str]:
    """Split on spaces; a backslash before a space makes it literal."""
    words: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(query):
        c = query[i]
        if c == "\\" and i + 1 < len(query) and query[i + 1] == " ":
            cur.append(" ")
            i += 2
            continue
        if c == " ":
            if cur:
                words.append("".join(cur))
                cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        words.append("".join(cur))
    return words


def parse(query: str, *, literal: bool = False) -> Query:
    """The terms of ``query``. A term that is only operators (``!``,
    ``^``, ``'``, ``$``) is ignored. ``literal``: the whole query is one
    fuzzy term, spaces and operators included (text typed in a Buffer)."""
    ignore_case = query == _lower(query)
    if literal:
        return Query((Term(_lower(query) if ignore_case else query, Kind.FUZZY),) if query else (), ignore_case)
    terms: list[Term] = []
    for word in _split(query):
        negate = word.startswith("!")
        if negate:
            word = word[1:]
        kind = Kind.EXACT if negate else Kind.FUZZY
        if word.startswith("'"):
            word, kind = word[1:], Kind.EXACT
        elif word.startswith("^"):
            word, kind = word[1:], Kind.PREFIX
        if word.endswith("$") and len(word) > 0:
            word = word[:-1]
            kind = Kind.EQUAL if kind is Kind.PREFIX else Kind.SUFFIX
        if not word:
            continue
        terms.append(Term(_lower(word) if ignore_case else word, kind, negate))
    return Query(tuple(terms), ignore_case)


# --- scoring ---------------------------------------------------------------------------


def _bonus(label: str, j: int) -> int:
    """fzy's bonus for matching ``label[j]``, from the character before it."""
    c = label[j]
    if not c.isalnum():
        return 0
    prev = label[j - 1] if j else "/"
    if prev in _SLASHES:
        return MATCH_SLASH
    if prev in _WORD_SEPARATORS:
        return MATCH_WORD
    if prev == ".":
        return MATCH_DOT
    if c.isupper() and prev.islower():
        return MATCH_CAPITAL
    return 0


def _fuzzy(needle: str, hay: str, label: str, want_positions: bool) -> tuple[int, tuple[int, ...]] | None:
    """fzy's score of ``needle`` in ``hay`` (``label``, lowered if case is
    ignored; bonuses read ``label``), and the best positions if wanted.

    The dynamic program keeps, per needle character, only the label
    positions where it occurs between its earliest and latest feasible
    place. ``D`` is the best score with that character matched there; the
    best score up to a position with gaps (fzy's ``M``) is a running
    maximum over the previous row. Ties go to the later position, as in
    fzy's backtrace.
    """
    n, m = len(needle), len(hay)
    if n > m:
        return None
    lo: list[int] = []
    j = 0
    for ch in needle:
        j = hay.find(ch, j)
        if j < 0:
            return None
        lo.append(j)
        j += 1
    if n == m:
        return SCORE_EXACT, tuple(range(n))
    if m > MAX_LABEL:
        return SCORE_LONG, tuple(lo)
    hi = [0] * n
    j = m
    for i in range(n - 1, -1, -1):
        j = hay.rfind(needle[i], lo[i], j)
        hi[i] = j

    # Row 0.
    ch = needle[0]
    cols: list[int] = []
    scores: list[int] = []
    j = lo[0]
    while 0 <= j <= hi[0]:
        cols.append(j)
        scores.append(j * GAP_LEADING + _bonus(label, j))
        j = hay.find(ch, j + 1)
    rows: list[dict[int, int]] = []  # per row after the first: column -> previous row's column

    for i in range(1, n):
        ch = needle[i]
        prev_cols, prev_scores = cols, scores
        prev_at = dict(zip(prev_cols, prev_scores, strict=True))
        cols, scores = [], []
        back: dict[int, int] = {}
        k = 0
        best = None  # max over the previous row, left of j, of D - GAP_INNER * column
        best_col = -1
        j = lo[i]
        while 0 <= j <= hi[i]:
            while k < len(prev_cols) and prev_cols[k] < j:
                v = prev_scores[k] - GAP_INNER * prev_cols[k]
                if best is None or v >= best:
                    best, best_col = v, prev_cols[k]
                k += 1
            assert best is not None  # lo[i - 1] < lo[i] <= j
            score = best + GAP_INNER * (j - 1) + _bonus(label, j)
            from_col = best_col
            consecutive = prev_at.get(j - 1)
            if consecutive is not None and consecutive + MATCH_CONSECUTIVE >= score:
                score, from_col = consecutive + MATCH_CONSECUTIVE, j - 1
            cols.append(j)
            scores.append(score)
            back[j] = from_col
            j = hay.find(ch, j + 1)
        rows.append(back)

    # The trailing gap; ties go to the later column.
    total = scores[0] + GAP_TRAILING * (m - 1 - cols[0])
    end = cols[0]
    for c, s in zip(cols, scores, strict=True):
        v = s + GAP_TRAILING * (m - 1 - c)
        if v >= total:
            total, end = v, c
    if not want_positions:
        return total, ()
    positions = [end]
    for back in reversed(rows):
        positions.append(back[positions[-1]])
    positions.reverse()
    return total, tuple(positions)


def _fixed(hay: str, label: str, start: int, length: int) -> int:
    """fzy's score for matching ``length`` characters at ``start`` in a row."""
    m = len(hay)
    if length == m:
        return SCORE_EXACT
    if m > MAX_LABEL:
        return SCORE_LONG
    return (start * GAP_LEADING + _bonus(label, start) + (length - 1) * MATCH_CONSECUTIVE
            + GAP_TRAILING * (m - start - length))


def _substring(needle: str, hay: str, label: str) -> tuple[int, tuple[int, ...]] | None:
    """The best-scoring occurrence of ``needle`` in ``hay``."""
    j = hay.find(needle)
    if j < 0:
        return None
    best, at = _fixed(hay, label, j, len(needle)), j
    while (j := hay.find(needle, j + 1)) >= 0:
        s = _fixed(hay, label, j, len(needle))
        if s > best:
            best, at = s, j
    return best, tuple(range(at, at + len(needle)))


def _term(t: Term, hay: str, label: str, want_positions: bool) -> tuple[int, tuple[int, ...]] | None:
    """A positive term's score and positions in ``hay``."""
    n = len(t.text)
    if t.kind is Kind.FUZZY:
        return _fuzzy(t.text, hay, label, want_positions)
    if t.kind is Kind.EXACT:
        return _substring(t.text, hay, label)
    if t.kind is Kind.PREFIX:
        return (_fixed(hay, label, 0, n), tuple(range(n))) if hay.startswith(t.text) else None
    if t.kind is Kind.SUFFIX:
        m = len(hay)
        return (_fixed(hay, label, m - n, n), tuple(range(m - n, m))) if hay.endswith(t.text) else None
    return (SCORE_EXACT, tuple(range(n))) if hay == t.text else None


def _rejects(t: Term, hay: str) -> bool:
    """Whether a negative term rules ``hay`` out."""
    if t.kind is Kind.PREFIX:
        return hay.startswith(t.text)
    if t.kind is Kind.SUFFIX:
        return hay.endswith(t.text)
    if t.kind is Kind.EQUAL:
        return hay == t.text
    return t.text in hay


def _matches(q: Query, hay: str, label: str, want_positions: bool) -> tuple[int, tuple[int, ...]] | None:
    total = 0
    found: set[int] = set()
    for t in q.terms:
        if t.negate:
            if _rejects(t, hay):
                return None
            continue
        r = _term(t, hay, label, want_positions)
        if r is None:
            return None
        total += r[0]
        found.update(r[1])
    return total, tuple(sorted(found))


def score(query: str, text: str, *, literal: bool = False) -> tuple[int, tuple[int, ...]] | None:
    """``text``'s score for ``query`` (higher is better) and the matched
    positions (code-point indices, ascending), or None if it doesn't match."""
    return match(parse(query, literal=literal), text)


def match(q: Query, text: str, positions: bool = True) -> tuple[int, tuple[int, ...]] | None:
    """``score`` for a parsed query; without ``positions`` they come back empty."""
    return _matches(q, _lower(text) if q.ignore_case else text, text, positions)


# --- ranking ---------------------------------------------------------------------------


def _prefilter(t: Term) -> Callable[[str], object]:
    """Whether a label matches ``t``, in one C-level call (a regex for a
    subsequence), so only matches are scored."""
    if t.negate:
        return lambda hay: not _rejects(t, hay)
    if t.kind is Kind.FUZZY:
        parts: list[str] = []
        for c in t.text:
            e = re.escape(c)
            parts.append(e if not parts else f"[^{e}]*{e}")
        return re.compile("".join(parts), re.DOTALL).search
    if t.kind is Kind.EXACT:
        return lambda hay: t.text in hay
    if t.kind is Kind.PREFIX:
        return lambda hay: hay.startswith(t.text)
    if t.kind is Kind.SUFFIX:
        return lambda hay: hay.endswith(t.text)
    return lambda hay: hay == t.text


def _detail_pattern(t: Term, ignore_case: bool) -> re.Pattern[str] | None:
    """Finds ``t`` in a detail as written, or None if ``t`` is about the label only."""
    if t.kind not in (Kind.FUZZY, Kind.EXACT):
        return None
    start = r"(?<!\w)" if t.kind is Kind.FUZZY else ""
    return re.compile(start + re.escape(t.text), re.IGNORECASE if ignore_case else 0)


@dataclass(frozen=True, slots=True)
class _Row:
    """How a ``match_detail`` candidate matched."""

    described: int  # terms only its detail matched
    score: int  # of the terms its label matched
    positions: tuple[int, ...]
    detail_positions: tuple[int, ...]


def _match_row(terms: Sequence[tuple[Term, re.Pattern[str] | None]], hay: str, c: Candidate[Any],
               want_positions: bool) -> _Row | None:
    described = total = 0
    found: set[int] = set()
    detail_found: set[int] = set()
    for t, pattern in terms:
        if t.negate:
            if _rejects(t, hay) or (pattern is not None and pattern.search(c.detail)):
                return None
            continue
        r = _term(t, hay, c.label, want_positions)
        if r is not None:
            total += r[0]
            found.update(r[1])
            continue
        m = pattern.search(c.detail) if pattern is not None else None
        if m is None:
            return None
        described += 1
        detail_found.update(range(*m.span()))
    return _Row(described, total, tuple(sorted(found)), tuple(sorted(detail_found)))


def _implies(new: Term, old: Term) -> bool:
    """Whether every label matching ``new`` also matches ``old``."""
    if old.negate or new.negate:
        return new == old
    if old.kind is Kind.FUZZY:
        # In a detail, abc matches at the start of a word: a subsequence or 'abc doesn't imply that.
        return new.kind is not Kind.EXACT and new.text.startswith(old.text)
    if new.kind is Kind.FUZZY:
        return False
    if old.kind is Kind.EXACT:
        return old.text in new.text
    if old.kind is Kind.PREFIX:
        return new.kind in (Kind.PREFIX, Kind.EQUAL) and new.text.startswith(old.text)
    if old.kind is Kind.SUFFIX:
        return new.kind in (Kind.SUFFIX, Kind.EQUAL) and new.text.endswith(old.text)
    return new == old


def narrows(new: Query, old: Query) -> bool:
    """Whether ``new`` matches only labels that ``old`` matched."""
    return new.ignore_case == old.ignore_case and all(any(_implies(n, o) for n in new.terms) for o in old.terms)


class Ranker:
    """A ``prompt.rank`` (``core_settings.Ranker``) that remembers its last
    run, so typing more of a query rescans only the candidates that
    matched before. The memory is keyed by the candidates sequence's
    identity and assumes it only grows by appending (as a prompt's pool
    does); anything else is a fresh scan.
    """

    def __init__(self) -> None:
        self._source: Sequence[Candidate[Any]] | None = None
        self._size = 0
        self._last: Candidate[Any] | None = None
        self._lowered: list[str] = []
        self._query: Query | None = None
        self._matched: list[int] = []

    def __call__(self, text: str, candidates: Sequence[Candidate[Any]], limit: int) -> Sequence[Candidate[Any]]:
        q = parse(text)
        if not q.terms:
            return candidates[:limit]
        same = (candidates is self._source and len(candidates) >= self._size
                and (self._size == 0 or candidates[self._size - 1] is self._last))
        if not same:
            self._source, self._size, self._lowered, self._query, self._matched = candidates, 0, [], None, []
        if q.ignore_case and len(self._lowered) < len(candidates):
            self._lowered.extend(_lower(candidates[i].label) for i in range(len(self._lowered), len(candidates)))
        if self._query is not None and narrows(q, self._query):
            pool: Sequence[int] = self._matched + list(range(self._size, len(candidates)))
        else:
            pool = range(len(candidates))
        hays: Sequence[str] = self._lowered if q.ignore_case else [c.label for c in candidates]
        matched, kept = _rank(q, candidates, hays, pool, limit)
        self._size = len(candidates)
        self._last = candidates[-1] if candidates else None
        self._query, self._matched = q, matched
        return kept


def best(typed: str, labels: Sequence[str], limit: int) -> list[str]:
    """``interfaces.matching.best``."""
    q = parse(typed, literal=True)
    if not q.terms:
        return list(labels[:limit])
    test = _prefilter(q.terms[0])
    scored = []
    for i, label in enumerate(labels):
        hay = _lower(label) if q.ignore_case else label
        if test(hay) and (r := _matches(q, hay, label, False)) is not None:
            scored.append((-r[0], len(label), i))
    return [labels[i] for _, _, i in heapq.nsmallest(limit, scored)]


def rank(text: str, candidates: Sequence[Candidate[Any]], limit: int) -> Sequence[Candidate[Any]]:
    """The ``core_settings.Ranker`` for this matcher, without memory."""
    q = parse(text)
    if not q.terms:
        return candidates[:limit]
    hays = [_lower(c.label) for c in candidates] if q.ignore_case else [c.label for c in candidates]
    return _rank(q, candidates, hays, range(len(candidates)), limit)[1]


def _rank(q: Query, candidates: Sequence[Candidate[Any]], hays: Sequence[str], pool: Sequence[int],
          limit: int) -> tuple[list[int], list[Candidate[Any]]]:
    """All of ``pool`` that match, in order, and the best ``limit`` of
    them with positions."""
    tests = [_prefilter(t) for t in sorted(q.terms, key=lambda t: t.kind is Kind.FUZZY)]
    terms = [(t, _detail_pattern(t, q.ignore_case)) for t in q.terms]
    rows: dict[int, _Row] = {}
    matched = []
    for i in pool:
        if candidates[i].match_detail:
            row = _match_row(terms, hays[i], candidates[i], False)
            if row is not None:
                rows[i] = row
                matched.append(i)
        elif all(test(hays[i]) for test in tests):
            matched.append(i)
    if not q.positive:
        return matched, [candidates[i] for i in matched[:limit]]
    scored = []
    for i in matched:
        size = len(candidates[i].label)
        if (row := rows.get(i)) is not None:
            scored.append((row.described, -row.score, size, i))
        elif (r := _matches(q, hays[i], candidates[i].label, False)) is not None:
            scored.append((0, -r[0], size, i))
    best = heapq.nsmallest(limit, scored)
    kept = []
    for _, _, _, i in best:
        c = candidates[i]
        if i in rows:
            row = _match_row(terms, hays[i], c, True)
            assert row is not None
            kept.append(replace(c, positions=row.positions, detail_positions=row.detail_positions))
            continue
        r = _matches(q, hays[i], c.label, True)
        assert r is not None
        kept.append(replace(c, positions=r[1]))
    return matched, kept
