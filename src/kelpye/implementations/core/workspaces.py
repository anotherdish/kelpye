"""Workspaces, directory config files and Workspace Trust.

A Workspace is found by its markers (``workspace.markers``) or opened
explicitly; it isn't a Scope. The disk says which directories hold a
marker: ``_look`` asks it again for a whole chain and keeps the answers for
``workspace_of``, which can't wait. Directory config files follow
``hosts/workspace.py``: on each open or save beneath a directory, the
chain is walked (``scope.config_files``); a file found is read once as
config values at its directory's Scope, then watched through its Host
and read again when it changes. Whether its values count is decided by
``settings`` through ``trusted_directory``: ``trust_of`` the directory.

Trust lives in a ``TrustStore`` (``trust_store.py``) under the core's
``state_dir``, read at start and on ``config-reload``. Each walk is a
``workspace.config_files`` span, each read or save of the store a
``workspace.trust-store`` span and each ``scan`` a ``workspace.scan`` span
with its ``dirs`` listed and ``found`` counts (no paths).
"""

from __future__ import annotations

import asyncio
import logging
import tomllib
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator, Iterator, Mapping, Sequence
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.trust_store import FILE, Records, TrustStore
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import DirectoryScope, directory
from kelpye.interfaces.hosts.host import FileKind, Host, HostError
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location, where
from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye.interfaces.hosts.workspace import (
    MAX_SCAN_DIRS,
    MAX_SCAN_FOUND,
    SCAN_SKIPPED,
    TrustChoice,
    TrustOffer,
    TrustRecord,
    TrustSource,
    WorkingRootReason,
    Workspace,
    WorkspaceRecord,
    too_broad,
)
from kelpye.interfaces.runtime.command import ClientContext, Unattended
from kelpye.interfaces.runtime.events import ConfigFileLoaded, WorkspaceOpened, WorkspaceTrustChanged
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, Candidate, Prompt, PromptCancelled

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core
    from kelpye.interfaces.text.buffer import Buffer

log = logging.getLogger("kelpye.workspaces")

MAX_SETTINGS_BYTES = 1024 * 1024
SETTINGS_FILE = (".kelpye", "settings.toml")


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
        self.store = TrustStore(core.state_dir, self._report)
        self._open: dict[Location, Workspace] = {}
        self._files: dict[Location, asyncio.Task[None] | None] = {}  # directory with a loaded file -> its watch
        self._explicit: set[Location] = set()  # opened by ``open``: Workspaces with or without markers
        self._marked: set[Location] = set()  # directories that held a marker when last looked at
        self._asking = asyncio.Lock()  # one trust question at a time

    async def open(self, root: Location) -> Workspace:
        self._explicit.add(root)
        async with self._looked(root, await self.core.hosts.get(root.host)):
            return await self._opened(root)

    async def _opened(self, root: Location) -> Workspace:
        existing = self._open.get(root)
        if existing is not None:
            return existing
        ws = Workspace(root)
        self._open[root] = ws
        await self.read_directories(root)
        ref = directory(root.host, root.path)
        self.core.publish(WorkspaceOpened(scope=self.core.scopes.path_of(ref), workspace=ws))
        self.core.buffers.rebind_within(root)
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
        async with self._looked(start, host):
            return await self._open_nearest(start)

    async def look_again(self, dir: Location) -> None:
        """``dir``'s Workspace and config files as they are on disk now, for
        what is already open there. An unreachable Host leaves them as they
        were."""
        try:
            await self.discover(dir)
            await self.read_directories(dir)
        except (HostError, OSError):
            log.warning("couldn't look for the Workspace of %s", dir.uri(), exc_info=True)

    async def _open_nearest(self, dir: Location) -> Workspace | None:
        ws = self.workspace_of(dir)
        return await self._opened(ws.root) if ws is not None else None

    @asynccontextmanager
    async def _looked(self, dir: Location, host: Host) -> AsyncGenerator[None]:
        """``_look``, then bind the Buffers beneath what changed again on
        leaving, so the body can read their config files first. Even when it
        fails: the next look won't see that change."""
        changed = await self._look(dir, host)
        try:
            yield
        finally:
            if changed is not None:
                self.core.buffers.rebind_within(changed)

    async def _look(self, dir: Location, host: Host) -> Location | None:
        """Ask the disk which directories of ``dir``'s chain hold a marker.
        Those that no longer do are no longer open, unless opened explicitly.
        Returns the outermost directory whose answer changed."""
        markers = tuple(self.core.settings.get(core_settings.WORKSPACE_MARKERS))
        chain = tuple(_chain(dir))
        with self.core.tracer.span("workspace.look", owner="core") as span:
            held = await asyncio.gather(*(_marks_workspace(host, d, markers) for d in chain))
            changed: Location | None = None
            for d, holds in zip(chain, held, strict=True):
                if holds is not (d in self._marked):
                    changed = d
                if holds:
                    self._marked.add(d)
                else:
                    self._marked.discard(d)
                    if d not in self._explicit:
                        self._open.pop(d, None)
            span.set("dirs", len(chain))
            span.set("changed", changed is not None)
        return changed

    # --- directory config files ----------------------------------------------------

    async def read_directories(self, dir: Location) -> None:
        """Before a file comes to be in ``dir`` (open, save, a Workspace
        opening): read the config files of its chain not loaded yet, as
        ``scope.config_files`` allows."""
        await self._walk(dir, again=None)

    async def reread(self) -> None:
        """``config-reload``: read the trust store again, look for the
        Workspaces of open file Buffers again, then read every loaded file,
        and the chains of open file Buffers and Workspaces as
        ``scope.config_files`` now allows; files it no longer allows lose
        their values."""
        self.load(publish=True)
        dirs = {b.location.parent for b in self.core.buffers.all(unlisted=True) if b.location is not None}
        dirs |= set(self._open)
        again: set[Location] = set()
        for d in sorted(dirs, key=lambda d: d.uri()):
            try:
                async with self._looked(d, await self.core.hosts.get(d.host)):
                    await self._walk(d, again=again)
                    await self._open_nearest(d)
            except Exception:  # noqa: BLE001 - an unreachable Host must not stop the Reload
                log.warning("couldn't read the config files above %s", d.uri(), exc_info=True)
        for d in [d for d in self._files if d not in again]:
            self._drop(d)

    async def _walk(self, dir: Location, *, again: set[Location] | None) -> None:
        """``again``: during ``reread``, the directories looked at so far;
        loaded files are read again once each."""
        with self.core.tracer.span("workspace.config_files", owner="core"):
            host = await self.core.hosts.get(dir.host)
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

    def all(self) -> Sequence[Workspace]:
        return list(self._open.values())

    async def working_root(self, client: ClientContext | None, host: HostId | None = None, *,
                           buffer: Buffer | None = None) -> tuple[Location, WorkingRootReason]:
        if buffer is not None:
            try:
                await self.discover(buffer.directory)
            except (HostError, OSError):
                log.warning("couldn't look for the Workspace of %s", buffer.directory.uri(), exc_info=True)
            binding = buffer.workspace_binding
            if binding is not None and host in (None, binding.workspace.root.host):
                return binding.workspace.root, WorkingRootReason.EFFECTIVE
        reason = WorkingRootReason.CURRENT
        fallback = client.view.buffer.directory.host if client is not None else LOCAL
        if client is None:
            recent = self.core.clients.active()
            client, reason = (recent.context if recent is not None else None), WorkingRootReason.RECENT_CLIENT
        current = client.workspace if client is not None else None
        if host is None:
            host = current.root.host if current is not None else fallback
        if current is not None and current.root.host == host:
            return current.root, reason
        return Location(host, (await self.core.hosts.get(host)).home), WorkingRootReason.HOME

    def trust_of(self, location: Location) -> TrustRecord | None:
        best: TrustRecord | None = None
        for root, record in self.store.records.items():
            if (record.trust is not None and location.is_within(root)
                    and (best is None or len(root.path.parts) > len(best.root.path.parts))):
                best = record.trust
        return best

    def is_trusted(self, workspace: Workspace) -> bool:
        return self.trust_of(workspace.root) is not None

    def workspace_of(self, location: Location) -> Workspace | None:
        for d in _chain(location):
            if d in self._open or d in self._marked:
                return self._open.get(d) or Workspace(d)
        return None

    def trusted_directory(self, ref: DirectoryScope) -> bool:
        """Whether the config file at the DIRECTORY Scope ``ref`` is trusted."""
        return self.trust_of(ref.location) is not None

    async def trust(self, root: Location, source: TrustSource) -> TrustRecord:
        host = await self.core.hosts.get(root.host)
        if too_broad(root.path, host.home):
            what = "the Host's root" if root.path == root.path.parent else "the Host's home directory"
            raise ValueError(f"{root.uri()} isn't trusted as a Workspace: it holds {what}")
        own = self.store.records.get(root)
        if own is not None and own.trust is not None:
            return own.trust
        record = TrustRecord(root, datetime.now(UTC), source)
        with self._reresolving_within(root):
            self._save(root, lambda r: replace(r, trust=record))
        self._publish(root, True, source)
        return record

    async def untrust(self, root: Location) -> TrustRecord | None:
        own = self.store.records.get(root)
        if own is not None and own.trust is not None:
            with self._reresolving_within(root):
                self._save(root, lambda r: replace(r, trust=None))
            if (covering := self.trust_of(root)) is not None:
                return covering
            self._publish(root, False, None)
            return None
        return self.trust_of(root)

    async def ask_trust(self, prompt: Prompt, subject: str, root: Location, program: ResolvedProgram,
                        workspace: Workspace | None) -> TrustChoice | None:
        label = f"Start {subject} ({program.argv[0]}) for {where(root)}? It isn't trusted."
        if program.inside:
            label += f" Warning: the program is {program.real}, inside this untrusted Workspace."
        if workspace is not None and too_broad(workspace.root.path, (await self.core.hosts.get(root.host)).home):
            workspace = None  # it can't be trusted: offer only this once
        choices = [Candidate(c.value, c) for c in TrustChoice if c is not TrustChoice.TRUST]
        if workspace is not None:
            choices.append(Candidate(f"trust {where(workspace.root)}", TrustChoice.TRUST))
        async with self._asking:
            if self.trust_of(root) is not None:  # trusted in the question this waited for
                return TrustChoice.START
            try:
                answer = await prompt.choose(label, choices, answerer=USER)
            except PromptCancelled:
                return TrustChoice.DONT
            except (Unattended, RuntimeError):
                return None
        choice = answer if isinstance(answer, TrustChoice) else TrustChoice.DONT
        if choice is TrustChoice.TRUST and workspace is not None:
            try:
                await self.trust(workspace.root, TrustSource.PROMPT)
            except (ValueError, OSError) as e:
                self.core.notifications.notify(self.core.owner, f"Couldn't trust {workspace.root.uri()}: {e}",
                                               Level.ERROR)
        return choice

    async def offer_trust(self, prompt: Prompt, workspace: Workspace) -> TrustOffer | None:
        root = workspace.root
        if self.trust_of(root) is not None or too_broad(root.path, (await self.core.hosts.get(root.host)).home):
            return None
        label = f"Trust {where(root)}? Its config files and programs could then act for you."
        async with self._asking:
            try:
                answer = await prompt.choose(label, [Candidate(c.value, c) for c in TrustOffer], answerer=USER)
            except PromptCancelled:
                return TrustOffer.NOT_NOW
            except (Unattended, RuntimeError):
                return None
        if answer is TrustOffer.TRUST:
            await self.trust(root, TrustSource.PROMPT)
            return TrustOffer.TRUST
        return TrustOffer.NOT_NOW

    # --- favorites, visits and finding Workspaces ---------------------------------------------

    def records(self) -> Mapping[Location, WorkspaceRecord]:
        return dict(self.store.records)

    @property
    def records_file(self) -> Path | None:
        return self.store.dir / FILE if self.store.dir is not None else None

    async def set_favorite(self, root: Location, favorite: bool) -> WorkspaceRecord:
        with self.core.tracer.span("workspace.trust-store", owner="core", op=Label("save")):
            return self.store.update(root, lambda r: replace(r, favorite=favorite))

    async def visited(self, root: Location) -> WorkspaceRecord:
        now = datetime.now(UTC)
        with self.core.tracer.span("workspace.trust-store", owner="core", op=Label("save")):
            return self.store.update(root, lambda r: replace(r, last_visited=now))

    async def scan(self, roots: Sequence[Location], depth: int) -> AsyncIterator[Location]:
        markers = frozenset(self.core.settings.get(core_settings.WORKSPACE_MARKERS))
        with self.core.tracer.span("workspace.scan", owner="core") as span:
            dirs = found = 0
            seen: set[Location] = set()
            try:
                for start in roots:
                    host = await self.core.hosts.get(start.host)
                    queue: deque[tuple[Location, int]] = deque([(start, 0)])
                    while queue and dirs < MAX_SCAN_DIRS and found < MAX_SCAN_FOUND:
                        d, level = queue.popleft()
                        if d in seen:
                            continue
                        seen.add(d)
                        try:
                            entries = await host.list_dir(d.path)
                        except (OSError, ValueError):
                            continue
                        dirs += 1
                        if not too_broad(d.path, host.home) and any(e.name in markers for e in entries):
                            found += 1
                            yield d
                            continue
                        if level < depth:
                            queue.extend((d.child(e.name), level + 1) for e in sorted(entries, key=lambda e: e.name)
                                         if e.stat.kind is FileKind.DIRECTORY and not e.name.startswith(".")
                                         and e.name not in SCAN_SKIPPED)
            finally:
                span.set("dirs", dirs)
                span.set("found", found)

    # --- the trust store --------------------------------------------------------------------

    def load(self, *, publish: bool = False) -> None:
        """Read the trust store. With ``publish``, roots whose trust changed
        re-resolve and publish ``WorkspaceTrustChanged``."""
        with self.core.tracer.span("workspace.trust-store", owner="core", op=Label("load")) as span:
            after = self.store.read()
            span.set("records", len(after))
        if not publish:
            self.store.records = after
            return
        roots = set(_trusts(self.store.records)) ^ set(_trusts(after))
        with ExitStack() as stack:
            for root in roots:
                stack.enter_context(self._reresolving_within(root))
            self.store.records = after
        for root in sorted(roots, key=lambda r: r.uri()):
            trust = self.trust_of(root)
            self._publish(root, trust is not None, trust.source if trust is not None else None)

    def _save(self, root: Location, change: Callable[[WorkspaceRecord], WorkspaceRecord]) -> None:
        with self.core.tracer.span("workspace.trust-store", owner="core", op=Label("save")):
            self.store.update(root, change)

    def _publish(self, root: Location, trusted: bool, source: TrustSource | None) -> None:
        scope = self.core.scopes.path_of(directory(root.host, root.path))
        self.core.publish(WorkspaceTrustChanged(scope=scope, root=root, trusted=trusted, source=source))

    def _report(self, problem: str) -> None:
        log.warning("%s", problem)
        self.core.notifications.notify(self.core.owner, f"Workspace Trust ({FILE}): {problem}", Level.WARNING,
                                       key="workspace-trust-store")

    @contextmanager
    def _reresolving_within(self, root: Location) -> Generator[None]:
        """Around a change to the trust of config files under ``root``."""
        with ExitStack() as stack:
            for d in [d for d in self._files if d.is_within(root)]:
                stack.enter_context(self.core.settings.reresolving(directory(d.host, d.path)))
            yield


async def _marks_workspace(host: Host, dir: Location, markers: tuple[str, ...]) -> bool:
    if too_broad(dir.path, host.home):
        return False
    for marker in markers:
        try:
            await host.stat(dir.path / marker)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            continue
        return True
    return False


def _trusts(records: Records) -> dict[Location, TrustRecord]:
    return {root: r.trust for root, r in records.items() if r.trust is not None}
