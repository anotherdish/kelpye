"""Program resolution (hosts/programs.py)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, Host
from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye.interfaces.hosts.workspace import too_broad


async def resolve_program(
    host: Host, argv: Sequence[str], env: Mapping[str, str] | None, untrusted: PurePosixPath | None
) -> ResolvedProgram | None:
    program, *args = argv
    given = PurePosixPath(program)
    if untrusted is not None and too_broad(untrusted, host.home):
        untrusted = None  # the user's own PATH (~/.local/bin ...), not a repository's choice
    try:
        if given.is_absolute():
            path = given if (await host.stat(given)).kind is FileKind.FILE else None
        else:
            path = await host.which(program, env=env, exclude=untrusted)
        if path is None:
            return None
        real = await host.realpath(path)
        # A PATH entry outside the Workspace can still hold a link into it.
        inside = (untrusted is not None and not given.is_absolute()
                  and real.is_relative_to(await host.realpath(untrusted)))
    except (OSError, ValueError):
        return None
    return ResolvedProgram((str(path), *args), real, inside)
