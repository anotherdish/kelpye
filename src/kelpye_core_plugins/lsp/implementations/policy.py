"""Which program runs for a server (lsp/interfaces/policy.py)."""

from __future__ import annotations

from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, Host
from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted, NotStartedReason


async def resolve_command(
    host: Host, server: str, spec: ServerSpec, workspace: Location | None, trusted: bool
) -> tuple[str, ...] | NotStarted:
    program, *args = spec.command
    given = PurePosixPath(program)
    path: PurePosixPath | None
    try:
        if given.is_absolute():
            path = given if (await host.stat(given)).kind is FileKind.FILE else None
        else:
            path = await host.which(program, env=spec.env)
    except (OSError, ValueError):
        path = None
    if path is None:
        return NotStarted(server, NotStartedReason.NOT_FOUND, program)
    if workspace is not None and not trusted:
        real = Location(workspace.host, await host.realpath(path))
        root = Location(workspace.host, await host.realpath(workspace.path))
        if real.is_within(root):
            return NotStarted(server, NotStartedReason.INSIDE_WORKSPACE, str(real.path))
    return (str(path), *args)
