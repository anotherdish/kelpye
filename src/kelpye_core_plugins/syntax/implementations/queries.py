"""The base Highlight Query parts: the vendored queries in ``BASE_QUERIES``."""

from __future__ import annotations

import json

from kelpye_core_plugins.syntax.interfaces import GRAMMAR_NAME, GrammarName
from kelpye_core_plugins.syntax.interfaces.highlight import BASE_QUERIES, QUERY_FILE, QueryPart, QueryProvider


class VendoredQueries(QueryProvider):
    def __init__(self) -> None:
        provenance = json.loads((BASE_QUERIES / "provenance.json").read_text())
        self._name = f"tree-sitter-language-pack {provenance['pack']['version']}"

    @property
    def name(self) -> str:
        return self._name

    def highlights(self, grammar: GrammarName) -> QueryPart | None:
        if not isinstance(grammar, str) or not GRAMMAR_NAME.match(grammar):
            raise ValueError(f"not a grammar name: {grammar!r:.60}")
        path = BASE_QUERIES / grammar / QUERY_FILE
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        return QueryPart(grammar, "base", text, owner=self._name, path=path)
