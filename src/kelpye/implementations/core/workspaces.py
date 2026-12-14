"""Workspaces: discovery, ``.kelpye/settings.toml`` and the trust store (WP4,
configuration; ADR 0005).

Status: open (with ``WorkspaceOpened.pending``), discover, containing,
trust (in memory) and loading ``.kelpye/settings.toml`` as config values are
implemented. The on-disk ``TrustStore`` (``config_dir``, mode 0600) is WP4's.
"""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import DEFAULT, USER, ScopeKind, ScopeRef
from kelpye.interfaces.hosts.host import FileKind
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.events import WorkspaceOpened

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.workspaces")

MAX_SETTINGS_BYTES = 1024 * 1024
SETTINGS_FILE = (".kelpye", "settings.toml")


class TrustStore:
    """Trust decisions per (host, root). In memory when ``config_dir`` is None."""

    def __init__(self) -> None:
        self._trusted: set[str] = set()

    def is_trusted(self, root: Location) -> bool:
        return root.uri() in self._trusted

    def set(self, root: Location, trusted: bool) -> None:
        (self._trusted.add if trusted else self._trusted.discard)(root.uri())


class WorkspacesImpl:
    """Implements ``Workspaces``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.trust_store = TrustStore()
        self._open: dict[Location, Workspace] = {}

    @staticmethod
    def ref(workspace: Workspace) -> ScopeRef:
        return ScopeRef(ScopeKind.WORKSPACE, workspace.root.uri())

    async def open(self, root: Location) -> Workspace:
        existing = self._open.get(root)
        if existing is not None:
            return existing
        ws = Workspace(root)
        self._open[root] = ws
        ref = self.ref(ws)
        host_ref = ScopeRef(ScopeKind.HOST, root.host)
        self.core.scopes.open(ref, lambda: (ref, host_ref, USER, DEFAULT))
        await self._load_settings(ws)
        pending = self.core.settings.pending(ref)
        self.core.publish(WorkspaceOpened(scope=(ref, host_ref, USER, DEFAULT), workspace=ws, pending=pending))
        self.core.extensions.reconcile(ws)
        return ws

    async def _load_settings(self, ws: Workspace) -> None:
        location = ws.root.child(SETTINGS_FILE[0]).child(SETTINGS_FILE[1])
        host = await self.core.hosts.get(location.host)
        try:
            data, _ = await host.read(location.path, max_bytes=MAX_SETTINGS_BYTES)
        except (FileNotFoundError, NotADirectoryError):
            return
        except Exception:  # noqa: BLE001 - a bad config file must not stop opening
            log.warning("couldn't read %s", location.uri(), exc_info=True)
            return
        try:
            raw: dict[str, Any] = tomllib.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            log.warning("ignored malformed %s", location.uri())
            return
        self.core.settings.set_config(location.uri(), self.ref(ws), raw)

    async def discover(self, location: Location) -> Workspace | None:
        markers = self.core.settings.get(core_settings.WORKSPACE_MARKERS, (USER, DEFAULT))
        host = await self.core.hosts.get(location.host)
        directory = location.path
        try:
            if (await host.stat(directory)).kind is not FileKind.DIRECTORY:
                directory = directory.parent
        except FileNotFoundError:
            directory = directory.parent
        while True:
            for marker in markers:
                try:
                    await host.stat(directory / marker)
                except (FileNotFoundError, NotADirectoryError, PermissionError):
                    continue
                return await self.open(Location(location.host, directory))
            if directory.parent == directory:
                return None
            directory = directory.parent

    def containing(self, location: Location) -> Workspace | None:
        best: Workspace | None = None
        for ws in self._open.values():
            if location.is_within(ws.root) and (best is None or len(ws.root.path.parts) > len(best.root.path.parts)):
                best = ws
        return best

    def all(self) -> Sequence[Workspace]:
        return list(self._open.values())

    def is_trusted(self, workspace: Workspace) -> bool:
        return self.trust_store.is_trusted(workspace.root)

    def trusted_ref(self, ref: ScopeRef) -> bool:
        """Whether the WORKSPACE (or HOST) Scope ``ref`` is trusted."""
        if ref.kind is not ScopeKind.WORKSPACE:
            return False
        return any(self.ref(ws) == ref and self.is_trusted(ws) for ws in self._open.values())

    def trust(self, workspace: Workspace, trusted: bool) -> None:
        with self.core.settings.reresolving(self.ref(workspace)):
            self.trust_store.set(workspace.root, trusted)
