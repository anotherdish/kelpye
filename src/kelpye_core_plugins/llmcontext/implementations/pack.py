"""Fitting Items to the budget: a token estimate, cutting long text, and a
greedy fit by priority."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Priority, Why


def count_tokens(text: str) -> int:
    """An estimate: UTF-8 bytes over four, rounded up."""
    return math.ceil(len(text.encode("utf-8")) / 4)


def cut(body: str, max_lines: int) -> tuple[str, bool]:
    """``body``'s first ``max_lines`` lines and a marker line, if it had more."""
    lines = body.split("\n")
    if len(lines) <= max_lines:
        return body, False
    return "\n".join([*lines[:max_lines], f"[… {len(lines) - max_lines} more lines cut]"]), True


@dataclass(frozen=True, slots=True)
class Candidate:
    """An Item as gated, with its cost in tokens sent in full and as a link."""

    priority: Priority
    inclusion: Inclusion
    full: int
    link: int


def pack(candidates: Sequence[Candidate], budget: int) -> list[tuple[Inclusion, Why | None]]:
    """Each candidate's inclusion, with ``Why.OVER_BUDGET`` where it changed:
    REQUIRED ones first and always, then the rest by priority, highest first,
    each in full if it fits, else as a link if that fits, else left out."""
    out: list[tuple[Inclusion, Why | None]] = [(c.inclusion, None) for c in candidates]
    used = 0
    order = sorted(range(len(candidates)), key=lambda i: -candidates[i].priority)
    for i in order:
        c = candidates[i]
        if c.inclusion is Inclusion.EXCLUDED:
            continue
        cost = c.full if c.inclusion is Inclusion.INCLUDED else c.link
        if c.priority is Priority.REQUIRED or used + cost <= budget:
            used += cost
        elif c.inclusion is Inclusion.INCLUDED and used + c.link <= budget:
            used += c.link
            out[i] = (Inclusion.LINKED, Why.OVER_BUDGET)
        else:
            out[i] = (Inclusion.EXCLUDED, Why.OVER_BUDGET)
    return out
