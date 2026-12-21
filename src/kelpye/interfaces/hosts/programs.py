"""Which program runs for a command line kelpye starts on a Host, such as a
language server or an Agent Server. In an untrusted Workspace a repository
mustn't choose it quietly: ``PATH`` entries inside the Workspace are skipped,
and a program that still resolves inside it is reported so the user can be
warned."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import Host


@dataclass(frozen=True, slots=True)
class ResolvedProgram:
    """``argv`` with an absolute program; ``real`` is its real path on the
    Host, and ``inside`` whether a program found on ``PATH`` still lies
    within the untrusted Workspace."""

    argv: tuple[str, ...]
    real: PurePosixPath
    inside: bool


async def resolve_program(
    host: Host, argv: Sequence[str], env: Mapping[str, str] | None, untrusted: PurePosixPath | None
) -> ResolvedProgram | None:
    """``argv`` with its program made an absolute path: an absolute
    ``argv[0]`` as given if it is a file (the user's own choice, from
    code-only settings, so never ``inside``), else ``Host.which`` with
    ``env``, excluding the untrusted Workspace root ``untrusted``. None
    when there is none. An ``untrusted`` that is ``too_broad`` (a Workspace
    opened at home) excludes nothing: what lies there (``~/.local/bin``) is
    the user's own install, and no repository's markers make a Workspace
    of it; a project beneath it is its own root, and still excluded.
    """
    from kelpye.implementations.hosts.programs import resolve_program as _resolve

    return await _resolve(host, argv, env, untrusted)


__all__ = ["ResolvedProgram", "resolve_program"]
