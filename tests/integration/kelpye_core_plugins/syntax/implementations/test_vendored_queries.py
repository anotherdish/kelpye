"""The shipped Highlight Queries (``BASE_QUERIES``) against the Grammars
they were vendored for (``released`` installs each, conftest.py): every one
compiles whole, with no pattern disabled. The unit contract for their text
is tests/unit/kelpye_core_plugins/syntax/implementations/test_vendored_queries.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye import _native
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.syntax.interfaces import LANGUAGES
from kelpye_core_plugins.syntax.interfaces.highlight import BASE_QUERIES, QUERY_FILE, Highlighting
from tests.integration.kelpye_core_plugins.syntax.conftest import WANTED
from tests.unit.interfaces.harness import async_test, core

@pytest.mark.parametrize("grammar", WANTED)
def test_each_vendored_query_compiles_against_its_grammar(grammar: str, released: Path, grammar_env: Path) -> None:
    engine = _native.SyntaxEngine()
    try:
        text = (BASE_QUERIES / grammar / QUERY_FILE).read_text()
        query = engine.compile(_native.GrammarStore().loader(), grammar, text)
        assert query.capture_names
        assert query.disabled_patterns == ()
    finally:
        engine.close()


@async_test
async def test_legacy_and_unknown_capture_names_are_listed_not_translated(released: Path, grammar_env: Path) -> None:
    def setup(api: UserApi) -> None:
        from kelpye_core_plugins.syntax import SyntaxPlugin

        api.enable(SyntaxPlugin)
        api.values.set(LANGUAGES, ("python",))
        api.service(Highlighting).contribute(
            api, "python", '"if" @conditional\n(identifier) @variable\n((string) @_s (#eq? @_s "x"))\n"for" @repeat')

    async with core(setup, attach=False) as (api, _):
        composed = api.service(Highlighting).query("python")
        assert composed is not None
        assert [p.origin for p in composed.parts] == ["base", "plugin"]
        assert [(p.origin, name) for p, name in composed.unknown] == [("plugin", "conditional"), ("plugin", "repeat")]
