"""Workspaces, directory config files and the trust store.

A Workspace is found by its markers (``workspace.markers``) or opened
explicitly; it isn't a Scope. Directory config files follow
``hosts/workspace.py``: on each open or save beneath a directory, the
chain is walked (``scope.config_files``); a file found is read once as
config values at its directory's Scope, then watched through its Host
and read again when it changes. Whether its values count is decided by
``settings`` through ``trusted_directory``: the trust of the directory's
Workspace, its nearest ancestor (itself included) holding a marker or
opened explicitly.

Each walk is a ``workspace.config_files`` span (no paths). The on-disk
``TrustStore`` (``config_dir``, mode 0600) isn't implemented: trust is
kept in memory.
"""

from __future__ import annotations

import asyncio
import logging
import tomllib
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.scopes import location_of
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import ScopeRef, directory
from kelpye.interfaces.hosts.host import FileKind, Host
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.events import ConfigFileLoaded, WorkspaceOpened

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


def _settings_file(dir: Location) -> Location:
    return dir.child(SETTINGS_FILE[0]).child(SETTINGS_FILE[1])


def _chain(dir: Location) -> Iterator[Location]:
    """``dir`` and each ancestor, innermost first."""
    for p in (dir.path, *dir.path.parents):
        yield Location(dir.host, p)


class WorkspacesImpl:
    """Implements ``Workspaces``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.trust_store = TrustStore()
        self._open: dict[Location, Workspace] = {}
        self._files: dict[Location, asyncio.Task[None] | None] = {}  # directory with a loaded file -> its watch
        self._marked: dict[Location, bool] = {}  # directory -> holds one of ``_markers``
        self._markers: tuple[str, ...] = ()

    async def open(self, root: Location) -> Workspace:
        existing = self._open.get(root)
        if existing is not None:
            return existing
        ws = Workspace(root)
        with self._reresolving_within(root):  # its subtree may now take its trust
            self._open[root] = ws
        await self.read_directories(root)
        ref = directory(root.host, root.path)
        self.core.publish(WorkspaceOpened(scope=self.core.scopes.path_of(ref), workspace=ws))
        self.core.buffers.workspace_opened(root)
        return ws

    async def discover(self, location: Location) -> Workspace | None:
        host = await self.core.hosts.get(location.host)
        path = location.path
        try:
            if (await host.stat(path)).kind is not FileKind.DIRECTORY:
                path = path.parent
        except FileNotFoundError:
            path = path.parent
        start = Location(location.host, path)
        await self._scan_markers(start, host)
        for d in _chain(start):
            if self._marked.get(d):
                return await self.open(d)
        return None

    # --- directory config files ----------------------------------------------------

    async def read_directories(self, dir: Location) -> None:
        """Before a file comes to be in ``dir`` (open, save, a Workspace
        opening): read the config files of its chain not loaded yet, as
        ``scope.config_files`` allows; markers first, so trust is known
        when values land."""
        await self._walk(dir, again=None)

    async def reread(self) -> None:
        """``config-reload``: read every loaded file again, and the chains
        of open file Buffers and Workspaces as ``scope.config_files`` now
        allows; files it no longer allows lose their values."""
        dirs = {b.location.parent for b in self.core.buffers.all(unlisted=True) if b.location is not None}
        dirs |= set(self._open)
        again: set[Location] = set()
        for d in sorted(dirs, key=lambda d: d.uri()):
            try:
                await self._walk(d, again=again)
            except Exception:  # noqa: BLE001 - an unreachable Host must not stop the Reload
                log.warning("couldn't read the config files above %s", d.uri(), exc_info=True)
        for d in [d for d in self._files if d not in again]:
            self._drop(d)

    async def _walk(self, dir: Location, *, again: set[Location] | None) -> None:
        """``again``: during ``reread``, the directories looked at so far;
        loaded files are read again once each."""
        with self.core.tracer.span("workspace.config_files", owner="core"):
            host = await self.core.hosts.get(dir.host)
            await self._scan_markers(dir, host)
            nearest = self.core.settings.get(core_settings.SCOPE_CONFIG_FILES) == "nearest"
            for d in _chain(dir):
                if d.path == d.path.parent:
                    break  # a Host's root: its values come only from the user's config
                if again is not None and d in again:
                    found = d in self._files
                elif again is None and d in self._files:
                    found = True
                else:
                    if again is not None:
                        again.add(d)
                    found = await self._read_config(d, host)
                if found and nearest:
                    break

    async def _read_config(self, dir: Location, host: Host) -> bool:
        """Read ``dir``'s file into its Scope and watch it; whether there is one."""
        location = _settings_file(dir)
        try:
            data, _ = await host.read(location.path, max_bytes=MAX_SETTINGS_BYTES)
        except (FileNotFoundError, NotADirectoryError):
            self._drop(dir)
            return False
        except Exception:  # noqa: BLE001 - a bad config file must not stop opening
            log.warning("couldn't read %s", location.uri(), exc_info=True)
            return dir in self._files
        if dir not in self._files:
            self._files[dir] = self._watch(dir, host)
        try:
            raw: dict[str, Any] = tomllib.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            log.warning("ignored malformed %s", location.uri())
            raw = {}
        ref = directory(dir.host, dir.path)
        settings = self.core.settings
        settings.set_config(location.uri(), ref, raw)
        pending, ignored, unknown = settings.config_report(ref, raw)
        self.core.publish(ConfigFileLoaded(
            scope=self.core.scopes.path_of(ref), file=location, workspace=self.workspace_of(dir),
            pending=pending, ignored=ignored, unknown=unknown,
        ))
        return True

    def _watch(self, dir: Location, host: Host) -> asyncio.Task[None] | None:
        async def follow() -> None:
            try:
                async for _ in host.watch(_settings_file(dir).path):
                    if await self._read_config(dir, host) is False:
                        return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the values stay as last read
                log.warning("stopped watching %s", _settings_file(dir).uri(), exc_info=True)

        if self.core.closed:
            return None
        return self.core.spawn_detached(follow(), name="watch a directory config file")

    def _drop(self, dir: Location) -> None:
        """Forget ``dir``'s file and its values."""
        if dir not in self._files:
            return
        watch = self._files.pop(dir)
        if watch is not None and watch is not asyncio.current_task():
            watch.cancel()
        self.core.settings.set_config(_settings_file(dir).uri(), directory(dir.host, dir.path), {})

    async def _scan_markers(self, dir: Location, host: Host) -> None:
        markers = tuple(self.core.settings.get(core_settings.WORKSPACE_MARKERS))
        if markers != self._markers:
            self._marked.clear()
            self._markers = markers
        for d in _chain(dir):
            if d not in self._marked:
                self._marked[d] = await _holds_any(host, d, markers)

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

    def workspace_of(self, dir: Location) -> Workspace | None:
        """The directory's Workspace for trust: its nearest ancestor (itself
        included) that is open or holds a marker, open or not."""
        for d in _chain(dir):
            if d in self._open or self._marked.get(d):
                return self._open.get(d) or Workspace(d)
        return None

    def trusted_directory(self, ref: ScopeRef) -> bool:
        """Whether the config file at the DIRECTORY Scope ``ref`` is trusted."""
        ws = self.workspace_of(location_of(ref))
        return ws is not None and self.is_trusted(ws)

    def trust(self, workspace: Workspace, trusted: bool) -> None:
        with self._reresolving_within(workspace.root):
            self.trust_store.set(workspace.root, trusted)

    @contextmanager
    def _reresolving_within(self, root: Location) -> Iterator[None]:
        """Around a change to the trust of config files under ``root``."""
        with ExitStack() as stack:
            for d in [d for d in self._files if d.is_within(root)]:
                stack.enter_context(self.core.settings.reresolving(directory(d.host, d.path)))
            yield


async def _holds_any(host: Host, dir: Location, markers: tuple[str, ...]) -> bool:
    for marker in markers:
        try:
            await host.stat(dir.path / marker)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        return True
    return False
