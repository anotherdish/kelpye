"""Import boundaries between the core and its bundled Plugins.

A bundled Plugin sees the core only through ``kelpye.interfaces``, like any
third-party Plugin, and the native engines through ``kelpye._native``
(typed in ``_native.pyi``). It may import another bundled Plugin's package root (for
its Plugin class, to name it in ``requires``) or its ``interfaces``; never
that Plugin's implementations. The core never imports the bundled Plugins,
except ``system-init.py``, which enables them as kelpye's defaults.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "src"
PLUGINS = SRC / "kelpye_core_plugins"
CORE = SRC / "kelpye"
CORE_MAY_IMPORT_PLUGINS = {CORE / "system-init.py"}


def imported(path: Path) -> Iterator[str]:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


def plugin_may_import(own: str, name: str) -> bool:
    if not name.startswith(("kelpye.", "kelpye_core_plugins")):
        return True
    if name.startswith("kelpye.interfaces") or name in ("kelpye_core_plugins", "kelpye._native"):
        return True
    parts = name.split(".")
    if parts[0] != "kelpye_core_plugins":
        return False
    return parts[1] == own or len(parts) == 2 or parts[2] == "interfaces"


@pytest.mark.parametrize("path", sorted(PLUGINS.rglob("*.py")), ids=lambda p: str(p.relative_to(PLUGINS)))
def test_a_plugin_imports_only_interfaces_and_itself(path: Path) -> None:
    own = path.relative_to(PLUGINS).parts[0].removesuffix(".py")
    for name in imported(path):
        assert plugin_may_import(own, name), f"{path.relative_to(SRC)} imports {name}"


@pytest.mark.parametrize("path", sorted(CORE.rglob("*.py")), ids=lambda p: str(p.relative_to(CORE)))
def test_the_core_never_imports_the_bundled_plugins(path: Path) -> None:
    if path in CORE_MAY_IMPORT_PLUGINS:
        return
    for name in imported(path):
        assert not name.startswith("kelpye_core_plugins"), f"{path.relative_to(SRC)} imports {name}"
