"""The shipped Highlight Queries (``BASE_QUERIES``), as
scripts/vendor_highlight_queries.py vendored them: current capture names,
only applied predicates, and provenance and a licence for each. That they
compile against their Grammars is tested in
tests/integration/kelpye_core_plugins/syntax/implementations.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from kelpye.interfaces import core_settings
from kelpye.interfaces.config.settings import Setting
from kelpye_core_plugins.syntax.interfaces import GRAMMAR_NAME
from kelpye_core_plugins.syntax.interfaces.highlight import BASE_QUERIES, CAPTURE_ROOTS, FACES, QUERY_FILE, QueryProvider
from scripts.vendor_highlight_queries import ARCHIVE_SHA256, SUPPORTED, captures, legacy_prefix, predicates

PROVENANCE = json.loads((BASE_QUERIES / "provenance.json").read_text())
VENDORED = sorted(PROVENANCE["languages"])


def query(grammar: str) -> Path:
    return BASE_QUERIES / grammar / QUERY_FILE


def test_every_vendored_directory_has_provenance() -> None:
    dirs = sorted(p.name for p in BASE_QUERIES.iterdir() if p.is_dir() and not p.name.startswith("__"))
    assert dirs == VENDORED
    assert {"python", "rust", "javascript", "typescript", "json", "toml", "yaml", "markdown", "bash", "c",
            "proto"} <= set(dirs)
    assert all(GRAMMAR_NAME.match(name) for name in dirs)
    assert PROVENANCE["pack"]["sha256"] == ARCHIVE_SHA256


@pytest.mark.parametrize("grammar", VENDORED)
def test_vendored_queries_use_only_current_capture_names(grammar: str) -> None:
    names = captures(query(grammar).read_text())
    assert names
    assert sorted(n for n in names if legacy_prefix(n) is not None) == []
    assert sorted(n for n in names if not n.startswith("_") and n.split(".")[0] not in CAPTURE_ROOTS) == []


@pytest.mark.parametrize("grammar", VENDORED)
def test_vendored_captures_have_a_declared_root_face(grammar: str) -> None:
    """Every drawing Capture the shipped queries make, ``@markup.heading``
    included, falls back at least to a core or this Plugin's root Face."""
    declared = {s.name.removeprefix("face.") for s in (*vars(core_settings).values(), *FACES)
                if isinstance(s, Setting) and s.name.startswith("face.")}
    roots = {n.split(".")[0] for n in captures(query(grammar).read_text()) if not n.startswith("_")}
    assert sorted(roots - declared - {"none", "spell", "nospell", "conceal", "embedded"}) == []


@pytest.mark.parametrize("grammar", VENDORED)
def test_vendored_queries_use_only_applied_predicates(grammar: str) -> None:
    assert predicates(query(grammar).read_text()) <= SUPPORTED


@pytest.mark.security
@pytest.mark.parametrize("grammar", VENDORED)
def test_vendored_queries_match_their_provenance_and_carry_a_licence(grammar: str) -> None:
    """A hand edit shows up here: re-vendor instead."""
    entry = PROVENANCE["languages"][grammar]
    assert hashlib.sha256(query(grammar).read_bytes()).hexdigest() == entry["sha256"]
    licence = (BASE_QUERIES / grammar / "LICENSE").read_text()
    for source in entry["sources"]:
        assert source["repo"].startswith("https://") and len(source["rev"]) == 40
        assert source["license"] and source["repo"] in licence
    assert grammar in {s["path"].split("/")[1] for s in entry["sources"]}


def test_the_base_provider_reads_the_vendored_queries() -> None:
    from kelpye_core_plugins.syntax.implementations.queries import VendoredQueries

    provider = VendoredQueries()
    assert isinstance(provider, QueryProvider)
    assert provider.name == f"tree-sitter-language-pack {PROVENANCE['pack']['version']}"
    part = provider.highlights("python")
    assert part is not None
    assert (part.grammar, part.origin, part.replace, part.owner, part.path) == (
        "python", "base", False, provider.name, query("python"))
    assert part.text == query("python").read_text()
    assert provider.highlights("cobol") is None
    with pytest.raises(ValueError):
        provider.highlights("../python")
