"""Bundled Plugins see the core only through ``kelpye.interfaces`` (ADR 0006),
like any third-party Plugin. One may import another bundled Plugin's package
root for its Plugin class, to name it in ``requires``, as a third-party Plugin
would through ``kelpye_core_plugins``; never that Plugin's internals."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4] / "src" / "kelpye_core_plugins"
PLUGIN_PACKAGES = {f"kelpye_core_plugins.{p.name}" for p in ROOT.iterdir() if (p / "__init__.py").exists()}


@pytest.mark.parametrize("path", sorted(ROOT.rglob("*.py")), ids=lambda p: str(p.relative_to(ROOT)))
def test_plugin_imports_only_interfaces_and_itself(path: Path) -> None:
    package = path.relative_to(ROOT).parts[0]
    own = f"kelpye_core_plugins.{package.removesuffix('.py')}"
    for node in ast.walk(ast.parse(path.read_text())):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names = [node.module]
        for name in names:
            if name.startswith(("kelpye.", "kelpye_core_plugins")):
                allowed = name.startswith(("kelpye.interfaces", own)) or name in PLUGIN_PACKAGES
                assert allowed, f"{path.name} imports {name}"
