"""The lsp Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("lsp-servers-show")
def lsp_servers_show() -> str:
    """Show the *lsp-servers* Buffer: this Buffer's servers (or why each
    isn't running) and every client, with its resolved command."""
    ...


@abstract_command("lsp-start")
def lsp_start(server: str | None = None) -> None:
    """Start this Buffer's language servers, asking first in an untrusted Workspace."""


@abstract_command("lsp-stop")
def lsp_stop(server: str | None = None) -> None:
    """Stop this Buffer's language servers."""


@abstract_command("lsp-restart")
def lsp_restart(server: str | None = None) -> None:
    """Restart this Buffer's language servers, resetting their crash backoff."""
