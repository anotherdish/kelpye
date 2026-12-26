"""Every test runs with the grammar cache in a private directory of the
test session, never the user's own, and with automatic grammar installs
off the network (``KELPYE_OFFLINE``), since the starter configuration installs
Grammars when a load ends. Tests of the ``syntax`` Plugin point the cache
elsewhere themselves.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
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


@pytest.fixture
def reloads_plugins() -> Iterator[None]:
    """For a test that runs ``config-reload``, which imports the bundled Plugins
    again: other tests in this process hold classes of the load before."""

    def bundled() -> dict[str, object]:
        return {n: m for n, m in sys.modules.items() if n.partition(".")[0] == "kelpye_core_plugins"}

    before = bundled()
    yield
    for name in bundled():
        del sys.modules[name]
    sys.modules.update(before)  # type: ignore[arg-type]
