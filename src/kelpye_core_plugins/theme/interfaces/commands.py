"""The theme Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command


@abstract_command("theme-load", label="load theme")
def theme_load(name: str = ASKED) -> None:
    """Apply a colour theme until the next load; theme.name sets it for good."""


@abstract_command("theme-list", label="list themes")
def theme_list() -> str:
    """Show every theme found, and which user files shadow bundled ones."""
    ...
