"""Pure policy: which program runs for a server, and when a crashed server
is restarted."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted


async def resolve_command(
    host: Host, server: str, spec: ServerSpec, workspace: Location | None, trusted: bool
) -> tuple[str, ...] | NotStarted:
    """``spec.command`` with its program made an absolute path: an absolute
    ``command[0]`` as given, else ``Host.which`` with ``spec.env``. NOT_FOUND
    when there is none. In an untrusted ``workspace``, a program whose real
    path (``Host.realpath``) lies inside the Workspace's is INSIDE_WORKSPACE:
    a repository can't supply the program that runs.
    """
    from kelpye_core_plugins.lsp.implementations.policy import resolve_command

    return await resolve_command(host, server, spec, workspace, trusted)


class RestartPolicy:
    """Crash backoff for one client: the n-th crash within ``WINDOW``
    seconds is restarted after ``DELAYS[n - 1]``; past ``LIMIT`` it isn't."""

    LIMIT: ClassVar[int] = 3
    WINDOW: ClassVar[float] = 180.0
    DELAYS: ClassVar[tuple[float, ...]] = (0.5, 2.0, 8.0)

    def __init__(self) -> None:
        self._crashes: list[float] = []

    def crashed(self, now: float) -> float | None:
        """Record a crash at ``now`` (monotonic seconds): the delay before
        restarting, or None to give up."""
        self._crashes = [t for t in self._crashes if now - t < self.WINDOW]
        self._crashes.append(now)
        n = len(self._crashes)
        return self.DELAYS[n - 1] if n <= self.LIMIT else None

    def reset(self) -> None:
        """Forget earlier crashes (a manual start)."""
        self._crashes.clear()
