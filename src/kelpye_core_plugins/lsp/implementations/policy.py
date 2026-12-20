"""Which program runs for a server (lsp/interfaces/policy.py)."""

from __future__ import annotations

from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.programs import ProgramRefusal, ProgramRefused, resolve_program
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted, NotStartedReason

_REASONS = {ProgramRefusal.NOT_FOUND: NotStartedReason.NOT_FOUND,
            ProgramRefusal.INSIDE_WORKSPACE: NotStartedReason.INSIDE_WORKSPACE}


async def resolve_command(
    host: Host, server: str, spec: ServerSpec, workspace: Location | None, trusted: bool
) -> tuple[str, ...] | NotStarted:
    found = await resolve_program(host, spec.command, spec.env, workspace, trusted)
    if isinstance(found, ProgramRefused):
        return NotStarted(server, _REASONS[found.reason], found.detail)
    return found
