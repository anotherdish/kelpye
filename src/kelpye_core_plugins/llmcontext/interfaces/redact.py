"""Redaction: secrets taken out of everything an LLM Context sends (Items'
titles, text and facts; never the user's question). The ``Redactor`` is a
Service at GLOBAL, looked up at each build, so ``init.py`` can wrap or
replace it. The bundled one applies a vendored subset of gitleaks' rules,
skipping those named in ``llmcontext.redact_off``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    description: str


@dataclass(frozen=True, slots=True)
class Redacted:
    """``text`` with each secret replaced by ``[redacted:<rule id>]``;
    ``counts`` how many each rule replaced, rules with none left out."""

    text: str
    counts: tuple[tuple[str, int], ...] = ()


class Redactor(ABC):
    @abstractmethod
    def rules(self) -> Sequence[Rule]:
        """The rules applied now."""

    @abstractmethod
    def redact(self, text: str) -> Redacted: ...
