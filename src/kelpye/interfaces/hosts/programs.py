"""Which program runs for a command line kelpye starts on a Host, such as a
language server or an Agent Server: a repository must never choose the
program kelpye runs for it unless its Workspace is trusted."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.location import Location


class ProgramRefusal(StrEnum):
    NOT_FOUND = "not-found"  # the program isn't on the Host
    INSIDE_WORKSPACE = "inside-workspace"  # the program resolves inside an untrusted Workspace


@dataclass(frozen=True, slots=True)
class ProgramRefused:
    """``detail`` is the program as given (NOT_FOUND) or its real path (INSIDE_WORKSPACE)."""

    reason: ProgramRefusal
    detail: str


async def resolve_program(
    host: Host, argv: Sequence[str], env: Mapping[str, str] | None, workspace: Location | None, trusted: bool
) -> tuple[str, ...] | ProgramRefused:
    """``argv`` with its program made an absolute path: an absolute
    ``argv[0]`` as given if it is a file, else ``Host.which`` with ``env``.
    NOT_FOUND when there is none. In an untrusted ``workspace``, a program
    whose real path (``Host.realpath``) lies inside the Workspace's is
    INSIDE_WORKSPACE.
    """
    from kelpye.implementations.hosts.programs import resolve_program as _resolve

    return await _resolve(host, argv, env, workspace, trusted)


__all__ = ["ProgramRefusal", "ProgramRefused", "resolve_program"]
