"""Workspaces, Workspace Trust and directory config files (CONTEXT.md).

A directory's Workspace is its nearest ancestor (itself included) that
holds a ``workspace.markers`` entry, as ``Workspaces.discover`` finds it,
open or not, or that was opened explicitly as a Workspace; that
Workspace's trust applies to the directory's ``.kelpye/settings.toml``
(``WorkspacePolicy``). A directory with no such ancestor is untrusted.

Directory config files. A directory's ``.kelpye/settings.toml`` holds
values at that directory's Scope, read as untrusted data:

- Which directories: for a file Buffer, each ancestor of its
  ``directory`` (itself included) under ``scope.config_files="all"``
  (the default), or only the nearest one holding a file under
  ``"nearest"``. Values at the Host's root directory never come from a
  file on the Host, only from the user's config (``api.at(directory(host))``).
- Trust: because ``.kelpye`` is a ``workspace.markers`` entry by default,
  a directory holding one is a Workspace root itself, so a nested
  ``.kelpye`` is its own Workspace and needs its own trust.
- When: only ``Buffers.open``, ``Buffers.save(to=)``, ``Workspaces.open``
  and ``config-reload`` look for files, never ``Buffers.create`` or
  ``Buffers.set_directory``, so a Buffer moved by its owner (a terminal
  following its shell) never makes the core read a file.
- A file found is read once, then watched through its Host and read
  again when it changes; a directory where none was found is checked
  again by each later open or save beneath it. ``config-reload`` reads
  every directory's file again as ``scope.config_files`` now allows.
- Each read publishes ``ConfigFileLoaded``, and ``SettingChanged`` for
  each effective value it changes. A file that goes away takes its values
  with it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from kelpye.interfaces.hosts.location import Location


@dataclass(frozen=True, slots=True)
class Workspace:
    """A project: a root directory on a Host, found by its markers. The
    root's Location is the Workspace's identity. Not a Scope: its config
    file's values are at ``directory(root)``.
    """

    root: Location


class Workspaces(Protocol):
    async def open(self, root: Location) -> Workspace:
        """Open the Workspace, read its root's ``.kelpye/settings.toml`` if
        not read yet (see the module docstring), and publish
        ``WorkspaceOpened``. The file's values land at ``directory(root)``.

        Values the file sets are subject to each Setting's ``WorkspacePolicy``:
        most stay inactive until the Workspace is trusted
        (``ConfigFileLoaded.pending``), and it can't bind keys. Opening an
        open Workspace returns the existing one.
        """
        ...

    async def discover(self, location: Location) -> Workspace | None:
        """Find the nearest directory, ``location`` itself or an ancestor,
        that contains a root marker (Setting ``workspace.markers``), and
        open it. None if there is none.
        """
        ...

    def containing(self, location: Location) -> Workspace | None:
        """The open Workspace with the deepest root that contains ``location``."""
        ...

    def all(self) -> Sequence[Workspace]: ...

    def is_trusted(self, workspace: Workspace) -> bool:
        """The saved decision for ``workspace``, open or not; False if
        there is none."""
        ...

    def trust(self, workspace: Workspace, trusted: bool) -> None:
        """Save the decision for the ``(host, root)`` pair, and re-resolve the
        affected Settings (which may rebuild Extensions). With
        ``config_dir=None`` the decision is kept in memory only (see
        ``start_core``).
        """
        ...
