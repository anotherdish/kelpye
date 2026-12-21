"""Which program runs for a server (lsp/interfaces/policy.py)."""

from __future__ import annotations

from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.programs import ResolvedProgram, resolve_program
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted, NotStartedReason


async def resolve_command(
    host: Host, server: str, spec: ServerSpec, untrusted: PurePosixPath | None
) -> ResolvedProgram | NotStarted:
    found = await resolve_program(host, spec.command, spec.env, untrusted)
    return found if found is not None else NotStarted(server, NotStartedReason.NOT_FOUND, spec.command[0])
