"""Program resolution (hosts/programs.py)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, Host
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.programs import ProgramRefusal, ProgramRefused


async def resolve_program(
    host: Host, argv: Sequence[str], env: Mapping[str, str] | None, workspace: Location | None, trusted: bool
) -> tuple[str, ...] | ProgramRefused:
    program, *args = argv
    given = PurePosixPath(program)
    path: PurePosixPath | None
    try:
        if given.is_absolute():
            path = given if (await host.stat(given)).kind is FileKind.FILE else None
        else:
            path = await host.which(program, env=env)
    except (OSError, ValueError):
        path = None
    if path is None:
        return ProgramRefused(ProgramRefusal.NOT_FOUND, program)
    if workspace is not None and not trusted:
        real = Location(workspace.host, await host.realpath(path))
        root = Location(workspace.host, await host.realpath(workspace.path))
        if real.is_within(root):
            return ProgramRefused(ProgramRefusal.INSIDE_WORKSPACE, str(real.path))
    return (str(path), *args)
