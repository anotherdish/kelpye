"""The bundled ``Redactor``: the vendored gitleaks rules (``gitleaks/rules.toml``)
applied as gitleaks applies them. A rule runs only when one of its keywords
is in the text (case-folded); a match is a secret when its secret group (the
``secretGroup``th, else the first non-empty group, else the whole match) has
at least the rule's Shannon entropy. Only the secret is replaced.

Regexes are compiled as ``regex.V1 | regex.ASCII``: Go's RE2 semantics, where
an inline ``(?i)`` applies from where it stands and classes are ASCII. Each
search has a timeout, so a pathological text can't stall a build; a rule
that times out replaces the whole text.
"""

from __future__ import annotations

import math
import tomllib
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import regex

from kelpye_core_plugins.llmcontext.interfaces.redact import Redacted, Redactor, Rule

RULES_FILE = Path(__file__).parent / "gitleaks" / "rules.toml"
SEARCH_SECONDS = 0.25


@dataclass(frozen=True, slots=True)
class _Compiled:
    rule: Rule
    pattern: regex.Pattern[str]
    keywords: tuple[str, ...]
    entropy: float
    group: int


@cache
def load_rules() -> tuple[_Compiled, ...]:
    data = tomllib.loads(RULES_FILE.read_text(encoding="utf-8"))
    return tuple(
        _Compiled(Rule(r["id"], r["description"]), regex.compile(r["regex"], regex.V1 | regex.ASCII),
                  tuple(k.lower() for k in r.get("keywords", ())), float(r.get("entropy", 0)),
                  int(r.get("secretGroup", 0)))
        for r in data["rules"])


def shannon(text: str) -> float:
    if not text:
        return 0.0
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in Counter(text).values())


def _secret_span(m: regex.Match[str], group: int) -> tuple[int, int]:
    if group and group <= len(m.groups()):
        return m.span(group)
    for i in range(1, len(m.groups()) + 1):
        if m.group(i):
            return m.span(i)
    return m.span()


class GitleaksRedactor(Redactor):
    def __init__(self, off: Callable[[], frozenset[str]] = frozenset) -> None:
        self._off = off

    def _active(self) -> list[_Compiled]:
        off = self._off()
        return [c for c in load_rules() if c.rule.id not in off]

    def rules(self) -> Sequence[Rule]:
        return [c.rule for c in self._active()]

    def redact(self, text: str) -> Redacted:
        counts: dict[str, int] = {}
        for c in self._active():
            lowered = text.lower()
            if c.keywords and not any(k in lowered for k in c.keywords):
                continue
            mark = f"[redacted:{c.rule.id}]"
            out: list[str] = []
            at = 0
            try:
                for m in c.pattern.finditer(text, timeout=SEARCH_SECONDS):
                    start, end = _secret_span(m, c.group)
                    if start < at or start == end or shannon(text[start:end]) < c.entropy:
                        continue
                    out += [text[at:start], mark]
                    at = end
                    counts[c.rule.id] = counts.get(c.rule.id, 0) + 1
            except TimeoutError:
                counts[c.rule.id] = counts.get(c.rule.id, 0) + 1
                text = mark
                continue
            text = "".join(out) + text[at:]
        return Redacted(text, tuple(sorted(counts.items())))
