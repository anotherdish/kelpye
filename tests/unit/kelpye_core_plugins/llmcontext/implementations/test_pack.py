"""Fitting Items to the token budget: the estimate, cutting long text, and
degrading lowest priority first."""

from __future__ import annotations

from kelpye_core_plugins.llmcontext.implementations.pack import Candidate, count_tokens, cut, pack
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Priority, Why

INCLUDED, LINKED, EXCLUDED = Inclusion.INCLUDED, Inclusion.LINKED, Inclusion.EXCLUDED


def test_tokens_are_utf8_bytes_over_four_rounded_up() -> None:
    assert count_tokens("") == 0
    assert count_tokens("abcd") == 1
    assert count_tokens("abcde") == 2
    assert count_tokens("é") == 1 and count_tokens("éé" * 2) == 2  # 2 bytes each


def test_cut_keeps_the_first_lines_and_says_how_many_went() -> None:
    body = "\n".join(f"l{i}" for i in range(10))
    assert cut(body, 10) == (body, False)
    text, was_cut = cut(body, 3)
    assert was_cut and text.split("\n")[:3] == ["l0", "l1", "l2"]
    assert "7 more lines" in text.split("\n")[3] and len(text.split("\n")) == 4


def candidates(*priorities: Priority, inclusion: Inclusion = INCLUDED) -> list[Candidate]:
    return [Candidate(p, inclusion, full=100, link=10) for p in priorities]


def test_everything_fits() -> None:
    got = pack(candidates(Priority.LOW, Priority.HIGH), 1000)
    assert got == [(INCLUDED, None), (INCLUDED, None)]


def test_lowest_priority_is_linked_first_then_left_out() -> None:
    order = (Priority.LOW, Priority.NORMAL, Priority.HIGH)
    assert pack(candidates(*order), 230) == [(LINKED, Why.OVER_BUDGET), (INCLUDED, None), (INCLUDED, None)]
    assert pack(candidates(*order), 150) == [(LINKED, Why.OVER_BUDGET), (LINKED, Why.OVER_BUDGET), (INCLUDED, None)]
    assert pack(candidates(*order), 105) == [(EXCLUDED, Why.OVER_BUDGET), (EXCLUDED, Why.OVER_BUDGET),
                                             (INCLUDED, None)]


def test_required_items_stay_whatever_the_budget() -> None:
    got = pack(candidates(Priority.REQUIRED, Priority.REQUIRED, Priority.HIGH), 50)
    assert got == [(INCLUDED, None), (INCLUDED, None), (EXCLUDED, Why.OVER_BUDGET)]


def test_linked_and_excluded_items_keep_their_place() -> None:
    got = pack([Candidate(Priority.HIGH, LINKED, 100, 10), Candidate(Priority.HIGH, EXCLUDED, 100, 10),
                Candidate(Priority.LOW, LINKED, 100, 10)], 15)
    assert got == [(LINKED, None), (EXCLUDED, None), (EXCLUDED, Why.OVER_BUDGET)]
