"""Workspaces and Workspace Trust (ADR 0005)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from kelpye.interfaces.hosts.location import Location


@dataclass(frozen=True, slots=True)
class Workspace:
    """A root directory on a Host. The root's Location is the Workspace's identity."""

    root: Location


class Workspaces(Protocol):
    async def open(self, root: Location) -> Workspace:
        """Open the Workspace, load its ``.kelpye/settings.toml`` as data, and
        publish ``WorkspaceOpened``.

        Values the file sets are subject to each Setting's ``WorkspacePolicy``:
        most stay inactive until the Workspace is trusted, and it can't bind
        keys. Opening an open Workspace returns the existing one.
        """
        ...

    async def discover(self, location: Location) -> Workspace | None:
        """Find the nearest parent directory of ``location`` that contains a
        root marker (setting ``workspace.markers``), and open it.
        """
        ...

    def containing(self, location: Location) -> Workspace | None:
        """The open Workspace with the deepest root that contains ``location``."""
        ...

    def all(self) -> Sequence[Workspace]: ...

    def is_trusted(self, workspace: Workspace) -> bool: ...

    def trust(self, workspace: Workspace, trusted: bool) -> None:
        """Save the decision for the ``(host, root)`` pair, and re-resolve the
        affected Settings (which may rebuild Extensions). With
        ``config_dir=None`` the decision is kept in memory only (see
        ``start_core``).
        """
        ...
