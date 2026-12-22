"""Ranking text the way the completion popup ranks its items, for a Provider
that has more than it can send."""

from __future__ import annotations

from collections.abc import Sequence


def best(typed: str, labels: Sequence[str], limit: int) -> list[str]:
    """The ``limit`` of ``labels`` that match ``typed`` best, as one literal
    fuzzy term; in their own order when it is empty. Safe in a thread."""
    from kelpye_core_plugins.completion.implementations import fuzzy

    return fuzzy.best(typed, labels, limit)


__all__ = ["best"]
