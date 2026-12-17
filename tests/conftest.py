"""Every test runs with the grammar cache in a private directory of the
test session, never the user's own, and with automatic grammar installs
off the network (``KELPYE_OFFLINE``), since the starter configuration installs
Grammars when a load ends. Tests of the ``syntax`` Plugin point the cache
elsewhere themselves.
"""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def _grammar_cache_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("grammar-cache")
    root.chmod(0o700)
    return root


@pytest.fixture(autouse=True)
def _no_grammar_downloads(monkeypatch: pytest.MonkeyPatch, _grammar_cache_root: Path) -> None:
    monkeypatch.setenv("KELPYE_OFFLINE", "1")
    monkeypatch.setenv("TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(_grammar_cache_root))
