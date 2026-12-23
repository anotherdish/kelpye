"""The syntax Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("syntax-grammars-install", label="install grammars",
                  consequence="Downloads tree-sitter grammars, native code kelpye later loads")
def syntax_grammars_install(names: tuple[str, ...] = ()) -> str:
    """Install tree-sitter grammars by name, or the missing ones of syntax.languages."""
    ...


@abstract_command("syntax-grammars-show", label="list grammars")
def syntax_grammars_show(all: bool = False) -> str:
    """Show the tree-sitter grammars wanted or installed (every known one with all), and where each came from."""
    ...


@abstract_command("syntax-grammars-clean", label="clean grammars")
def syntax_grammars_clean() -> tuple[str, ...]:
    """Remove every installed tree-sitter grammar from the cache."""
    ...


@abstract_command("syntax-at-point-describe", label="describe syntax at point")
def syntax_at_point_describe() -> str:
    """Show what highlights the cursor's position: each tree-sitter Capture there, the face it maps to and
    the faces that face builds on, the query file and line of its pattern, and the query parts in use."""
    ...
