"""The ``Clients`` Service (lsp/interfaces/client.py): keys and roots, the
trust gate, restarts, idle stops and the Buffers each client has open."""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from kelpye.interfaces.config.scope import GLOBAL, ScopePath, directory
from kelpye.interfaces.hosts.host import Host, HostUnavailable
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye.interfaces.hosts.workspace import (
    TrustChoice,
    Workspace,
    WorkspaceBinding,
    WorkspaceReasonKind,
    too_broad,
)
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    BufferClosed,
    BufferCreated,
    BufferMoved,
    BufferSaved,
    BufferTypeChanged,
    BufferWorkspaceChanged,
    EventRecord,
    HostConnected,
    SettingChanged,
    Subscription,
    ViewCreated,
    ViewSwitched,
    WorkspaceTrustChanged,
)
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lsp.implementations import server_requests
from kelpye_core_plugins.lsp.implementations.client import LspClient
from kelpye_core_plugins.lsp.implementations.log import ClientLog, clean
from kelpye_core_plugins.lsp.implementations.policy import resolve_command
from kelpye_core_plugins.lsp.implementations.progress import Progress
from kelpye_core_plugins.lsp.interfaces import (
    IDLE_SECONDS,
    LANGUAGE_SERVERS,
    LOG_BUFFER,
    SERVERS,
    SETTINGS,
    ServerSpec,
)
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    ClientState,
    ClientStateChanged,
    ClientStatus,
    Feature,
    LanguageClient,
    NotStarted,
    NotStartedReason,
)
from kelpye_core_plugins.lsp.interfaces.jsonrpc import Json
from kelpye_core_plugins.lsp.interfaces.policy import RestartPolicy

log = logging.getLogger(__name__)

LOST_GRACE = 0.05
"""After a server exits, how long a lost Host has to report itself before
the exit counts as a crash."""

type Gate = ClientKey | NotStarted


class _Managed:
    """What the registry keeps per client besides the client itself."""

    def __init__(self, client: LspClient) -> None:
        self.client = client
        self.progress = Progress(client)
        self.policy = RestartPolicy()
        self.active = False  # a supervisor is running, or about to start
        self.supervisor: asyncio.Task[None] | None = None
        self.run: ChildRegistrar | None = None
        self.stopping = False
        self.held = False  # stopped by the user or FAILED: opening a Buffer doesn't start it
        self.host_lost = False
        self.idle = 0  # bumped to cancel a pending idle stop
        self.sent_settings: Json = None


@dataclass(frozen=True, slots=True)
class _Place:
    """What a Buffer's launch root is looked up from."""

    location: Location | None
    binding: WorkspaceBinding | None

    @classmethod
    def of(cls, buffer: Buffer) -> _Place:
        return cls(buffer.location, buffer.workspace_binding)


class LspClients(Clients):
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._clients: dict[ClientKey, _Managed] = {}
        self._explained: dict[BufferId, dict[str, Gate]] = {}
        self._allowed: set[ClientKey] = set()
        self._declined: set[ClientKey] = set()
        self._asking: dict[ClientKey, asyncio.Future[TrustChoice | None]] = {}
        self._features: list[Feature] = []
        self._lone_cr: set[BufferId] = set()
        self._cr: dict[BufferId, tuple[int, bool]] = {}
        self._ids = itertools.count(1)
        self._logs: dict[str, itertools.count[int]] = {}
        api.subscribe(BufferCreated, self._on_created)
        api.subscribe(BufferTypeChanged, self._on_retyped)
        api.subscribe(BufferMoved, self._on_moved)
        api.subscribe(BufferWorkspaceChanged, self._on_rebound)
        api.subscribe(BufferClosed, self._on_closed)
        api.subscribe(BufferChanged, self._on_changed)
        api.subscribe(BufferSaved, self._on_saved)
        api.subscribe(ViewSwitched, self._on_switched)
        api.subscribe(ViewCreated, self._on_view)
        api.subscribe(HostConnected, self._on_host)
        api.subscribe(SettingChanged, self._on_setting)
        api.subscribe(WorkspaceTrustChanged, self._on_trust)
        api.spawn_task(self._open_all(), name="lsp: open Buffers")

    # --- Clients ------------------------------------------------------------------------------------

    def all(self) -> Sequence[ClientStatus]:
        return [m.client.status for m in self._clients.values()]

    def explain(self, buffer: Buffer) -> Sequence[ClientKey | NotStarted]:
        servers = self._servers(buffer)
        if (reason := self._static_reason(buffer)) is not None:
            return [NotStarted(s, reason) for s in servers]
        entries = self._explained.get(buffer.id, {})
        return [entries[s] for s in servers if s in entries]

    def for_buffer(self, buffer: Buffer) -> Sequence[LanguageClient]:
        return [m.client for m in self._clients.values()
                if m.client.state is ClientState.RUNNING and buffer in m.client.documents]

    async def start(self, server: str, buffer: Buffer, view: View | None) -> ClientKey | NotStarted:
        return await self._open_with(server, self._spec(server), buffer, view, manual=True)

    async def stop(self, key: ClientKey) -> None:
        await self._stop(self._clients[key], "stopped", hold=True)

    async def restart(self, key: ClientKey) -> None:
        m = self._clients[key]
        if m.active:
            await self._stop(m, "restarting", hold=True)
        self._launch(m, manual=True)

    def add_feature(self, feature: Feature) -> Subscription:
        self._features.append(feature)
        for m in self._clients.values():
            if m.client.state is ClientState.RUNNING and m.run is not None:
                self._run_feature(feature, m)
        return _FeatureSubscription(self._features, feature)

    # --- which Buffers, with which client -----------------------------------------------------------

    def _servers(self, buffer: Buffer) -> tuple[str, ...]:
        return self.api.settings.get(LANGUAGE_SERVERS, buffer)

    def _spec(self, server: str) -> ServerSpec:
        return self.api.settings.get(SERVERS)[server]

    def _static_reason(self, buffer: Buffer) -> NotStartedReason | None:
        if buffer.shared_text() is None:
            return NotStartedReason.MASKED
        if buffer.location is None:
            return NotStartedReason.NO_LOCATION
        if buffer.type.owned:
            return NotStartedReason.EXCLUDED_TYPE
        if self._has_cr(buffer):
            return NotStartedReason.LONE_CR
        return None

    def _has_cr(self, buffer: Buffer) -> bool:
        version, found = self._cr.get(buffer.id, (-1, False))
        if version != buffer.version:
            found = "\r" in str(buffer.text)
            self._cr[buffer.id] = (buffer.version, found)
        return found

    async def _evaluate(self, buffer: Buffer) -> None:
        for server in self._servers(buffer):
            try:
                spec = self._spec(server)
            except KeyError:
                self._explained.setdefault(buffer.id, {})[server] = NotStarted(
                    server, NotStartedReason.UNKNOWN_SERVER)
                continue
            await self._open_with(server, spec, buffer, None, manual=False)

    async def _open_with(self, server: str, spec: ServerSpec, buffer: Buffer, view: View | None, *,
                         manual: bool) -> Gate:
        place = _Place.of(buffer)
        result = await self._gate(server, spec, buffer, view, manual=manual)
        if self._wanted(server, buffer, place):
            self._explained.setdefault(buffer.id, {})[server] = result
        return result

    def _wanted(self, server: str, buffer: Buffer, place: _Place) -> bool:
        """Whether, after waiting, ``buffer`` still belongs with ``server`` as
        judged at ``place``. One that moved or was bound to another Workspace
        meanwhile is evaluated again by that Event."""
        return (self.api.buffers.get(buffer.id) is buffer and server in self._servers(buffer)
                and _Place.of(buffer) == place)

    async def _gate(self, server: str, spec: ServerSpec, buffer: Buffer, view: View | None, *,
                    manual: bool) -> Gate:
        binding = buffer.workspace_binding
        kind = binding.kind.value if binding is not None else "none"
        with self.api.span("lsp.gate", server=Label(server), kind=Label(kind)) as span:
            result = await self._gated(server, spec, buffer, view, manual=manual)
            span.set("result", Label(result.reason.value if isinstance(result, NotStarted) else "open"))
            return result

    async def _gated(self, server: str, spec: ServerSpec, buffer: Buffer, view: View | None, *,
                     manual: bool) -> Gate:
        if (reason := self._static_reason(buffer)) is not None:
            if reason is NotStartedReason.LONE_CR:
                self._lone_cr.add(buffer.id)
            return NotStarted(server, reason)
        place, location = _Place.of(buffer), buffer.location
        assert location is not None
        host = await self.api.host(location.host)
        found = await self._launch_root(host, spec, buffer)
        if found is None:
            return NotStarted(server, NotStartedReason.NO_ROOT)
        root, single_file = found
        key = ClientKey(location.host, server, root)
        trusted = self.api.workspaces.trust_of(root) is not None
        workspace = self.api.workspaces.workspace_of(root)
        untrusted = None if trusted else (workspace.root if workspace is not None else root).path
        program = await resolve_command(host, server, spec, untrusted)
        if isinstance(program, NotStarted):
            return replace(program, root=root)
        if not trusted and key not in self._allowed:
            if key in self._declined and not manual:
                return NotStarted(server, NotStartedReason.UNTRUSTED_DECLINED, root=root)
            answer = await self._ask(key, program, workspace, buffer, view)
            if answer is None:
                return NotStarted(server, NotStartedReason.NO_CLIENT_TO_ASK, root=root)
            if answer is TrustChoice.DONT:
                self._declined.add(key)
                return NotStarted(server, NotStartedReason.UNTRUSTED_DECLINED, root=root)
            self._allowed.add(key)
            self._declined.discard(key)
        if not self._wanted(server, buffer, place):
            return key
        m = self._clients.get(key) or self._create(key, spec, single_file)
        m.client.command = program.argv
        m.client.documents.add(buffer)
        m.idle += 1
        if not m.active and (manual or not m.held):
            self._launch(m, manual=manual)
        return key

    async def _launch_root(self, host: Host, spec: ServerSpec, buffer: Buffer) -> tuple[Location, bool] | None:
        """The root ``buffer``'s server runs at (True: single-file), rooted
        from its effective Workspace: from ``via`` up to the Workspace's
        root, so a file adopted from a project joins the project's server.

        A file adopted by an open, or chosen, has no server's word for being
        part of that project, so its own root markers are looked for too: a
        root they mark outside the Workspace that isn't trusted is where it
        is started instead, so a loose file beside another project's
        ``Cargo.toml`` is never fed to a trusted server that would run that
        project's build config."""
        binding = buffer.workspace_binding
        if binding is None:
            return await _root(host, spec, buffer.directory, None)
        top = binding.workspace.root
        if binding.kind is WorkspaceReasonKind.CHOSEN or (
                binding.kind is WorkspaceReasonKind.ADOPTED and binding.referrer is None):
            own = await _marked(host, spec, buffer.directory, None)
            if own is not None and not own.is_within(top) and self.api.workspaces.trust_of(own) is None:
                return own, False
        return await _root(host, spec, binding.via, top)

    def _detach(self, id: BufferId) -> None:
        self._explained.pop(id, None)
        for m in self._clients.values():
            if m.client.documents.remove(id) and not len(m.client.documents) and m.active:
                self._idle(m)

    # --- the trust gate -----------------------------------------------------------------------------

    async def _ask(self, key: ClientKey, program: ResolvedProgram, workspace: Workspace | None, buffer: Buffer,
                   view: View | None) -> TrustChoice | None:
        """Ask the user whether to start ``key``'s server; None when there
        is no Client to ask in. One question per key at a time."""
        if (pending := self._asking.get(key)) is not None:
            return await asyncio.shield(pending)
        future = self._asking[key] = asyncio.get_running_loop().create_future()
        answer: TrustChoice | None = None
        try:
            ctx = self.api.client_for(view) if view is not None else self._client_showing(buffer)
            if ctx is not None:
                answer = await self.api.workspaces.ask_trust(
                    ctx.prompt, f"the language server {key.server}", key.root, program, workspace)
        finally:
            del self._asking[key]
            future.set_result(answer)
        return answer

    def _client_showing(self, buffer: Buffer) -> ClientContext | None:
        """The most recently active Client with a View showing ``buffer``."""
        active = self.api.active_client()
        others = [c for c in self.api.clients() if c is not active]
        for ctx in ([active] if active is not None else []) + others:
            if any(v.buffer.id == buffer.id for v in ctx.layout.views()):
                return ctx
        return None

    # --- lifecycle ----------------------------------------------------------------------------------

    def _create(self, key: ClientKey, spec: ServerSpec, single_file: bool) -> _Managed:
        owner = self.api.child(f"client-{next(self._ids)}")
        n = next(self._logs.setdefault(key.server, itertools.count(1)))
        client = LspClient(self.api, key, spec, owner=owner, ui=owner.child("ui", label=f"lsp:{key.server}"),
                           log=ClientLog(owner, self.api.buffers, LOG_BUFFER.format(server=key.server, n=n)),
                           single_file=single_file)
        server_requests.install(self.api, client)
        m = self._clients[key] = _Managed(client)
        return m

    def _launch(self, m: _Managed, *, manual: bool) -> None:
        if manual:
            m.policy.reset()
            m.client.restarts = 0
        m.held = m.host_lost = False
        m.active = True
        m.client.owner.spawn_task(self._supervise(m), name=f"lsp {m.client.key.server}")

    def _set(self, m: _Managed, state: ClientState, reason: str | None = None) -> None:
        c = m.client
        if c.state is state and c.reason == reason:
            return
        c.state, c.reason = state, reason
        c.log.line(f"[{state.value}]" + (f" {reason}" if reason else ""))
        self.api.emit(ClientStateChanged(scope=root_path(c.key.root), status=c.status))

    async def _supervise(self, m: _Managed) -> None:
        c = m.client
        task = m.supervisor = asyncio.current_task()
        assert task is not None
        try:
            while True:
                self._set(m, ClientState.STARTING, c.reason if c.restarts else None)
                try:
                    host = await self.api.host(c.key.host)
                except HostUnavailable as e:
                    self._failed(m, str(e), host_lost=True)
                    return
                closed = asyncio.ensure_future(host.closed())
                try:
                    reason = await self._run(m, host)
                    if m.stopping:
                        return
                    if task.cancelling():  # a run that failed as it was cancelled: never restart it
                        raise asyncio.CancelledError(reason)
                    delay = m.policy.crashed(time.monotonic())
                    await asyncio.wait((closed,), timeout=LOST_GRACE if delay is None else delay)
                    if closed.done():
                        self._failed(m, f"{reason}: the Host was lost ({closed.result()})", host_lost=True)
                        return
                finally:
                    closed.cancel()
                if delay is None:
                    self._failed(m, reason, host_lost=False)
                    return
                c.restarts += 1
                self._set(m, ClientState.STARTING, reason)
        finally:
            m.active, m.supervisor = False, None
            await c.end()

    async def _run(self, m: _Managed, host: Host) -> str:
        """One run of the server; why it ended."""
        c = m.client
        try:
            await c.launch(host)
        except Exception as e:  # noqa: BLE001 - whatever the program or Host did, the run didn't start
            return f"didn't start: {type(e).__name__}: {e}"
        run = c.owner.child(f"run-{next(self._ids)}")
        m.run = run
        try:
            m.sent_settings = server_requests.settings(self.api, c)
            self._set(m, ClientState.RUNNING)
            c.documents.open_all()
            for feature in list(self._features):
                self._run_feature(feature, m)
            if not len(c.documents):
                self._idle(m)
            return await c.finished()
        finally:
            m.run = None
            run.close()
            m.progress.clear()
            c.documents.reset()
            await c.end()

    def _run_feature(self, feature: Feature, m: _Managed) -> None:
        run = m.run
        assert run is not None
        try:
            with run.acting():
                feature(m.client, run.in_scope(m.client.key.root))
        except Exception:
            log.exception("lsp feature %r failed for %s", feature, m.client.key.server)

    def _failed(self, m: _Managed, reason: str, *, host_lost: bool) -> None:
        m.held, m.host_lost = True, host_lost
        self._set(m, ClientState.FAILED, reason)
        if not host_lost:
            c = m.client
            with c.owner.acting():
                c.owner.notifications.notify(clean(
                    f"The language server {c.key.server} for {c.key.root.path} stopped after crashing "
                    f"{c.restarts + 1} times ({reason}); lsp-restart starts it again."), Level.ERROR)

    async def _stop(self, m: _Managed, reason: str, *, hold: bool) -> None:
        m.idle += 1
        m.held = hold
        if not m.active:
            if m.client.state is not ClientState.STOPPED:
                self._set(m, ClientState.STOPPED, reason)
            return
        m.stopping = True
        try:
            while m.active and m.supervisor is None:  # launched, not started yet
                await asyncio.sleep(0)
            self._set(m, ClientState.STOPPING)
            if m.run is not None:
                await m.client.shutdown()
            if (task := m.supervisor) is not None:
                task.cancel()
                await asyncio.wait((task,))
        finally:
            m.stopping = False
        self._set(m, ClientState.STOPPED, reason)

    def _idle(self, m: _Managed) -> None:
        m.idle += 1
        generation = m.idle

        async def stop_when_idle() -> None:
            await asyncio.sleep(self.api.settings.get(IDLE_SECONDS))
            if m.idle == generation and not len(m.client.documents):
                await self._stop(m, "idle", hold=False)

        self.api.spawn_task(stop_when_idle(), name=f"lsp idle {m.client.key.server}")

    # --- events -------------------------------------------------------------------------------------

    async def _open_all(self) -> None:
        for buffer in self.api.buffers.all(unlisted=True):
            await self._evaluate(buffer)

    async def _on_created(self, record: EventRecord[BufferCreated]) -> None:
        if (buffer := self.api.buffers.get(record.event.buffer)) is not None:
            await self._evaluate(buffer)

    async def _on_moved(self, record: EventRecord[BufferMoved]) -> None:
        if record.event.location != record.event.previous_location:
            await self._reopen(record.event.buffer)

    async def _on_retyped(self, record: EventRecord[BufferTypeChanged]) -> None:
        await self._reopen(record.event.buffer)

    async def _on_rebound(self, record: EventRecord[BufferWorkspaceChanged]) -> None:
        """Its effective Workspace changed, so may the client it belongs with."""
        await self._reopen(record.event.buffer)

    async def _reopen(self, id: BufferId) -> None:
        self._detach(id)
        if (buffer := self.api.buffers.get(id)) is not None:
            await self._evaluate(buffer)

    def _on_closed(self, record: EventRecord[BufferClosed]) -> None:
        id = record.event.buffer
        self._detach(id)
        self._lone_cr.discard(id)
        self._cr.pop(id, None)

    def _on_changed(self, record: EventRecord[BufferChanged]) -> None:
        buffer = self.api.buffers.get(record.event.buffer)
        if buffer is None:
            return
        if buffer.id in self._lone_cr:
            if not self._has_cr(buffer):
                self._lone_cr.discard(buffer.id)
                self.api.spawn_task(self._evaluate(buffer), name="lsp: reopen")
            return
        if any("\r" in e.text for batch in record.event.batches for e in batch) and self._has_cr(buffer):
            self._detach(buffer.id)
            if self._servers(buffer):
                self._lone_cr.add(buffer.id)
            return
        for m in self._clients.values():
            m.client.documents.changed(buffer)

    def _on_saved(self, record: EventRecord[BufferSaved]) -> None:
        if (buffer := self.api.buffers.get(record.event.buffer)) is not None:
            for m in self._clients.values():
                m.client.documents.saved(buffer)

    async def _on_switched(self, record: EventRecord[ViewSwitched]) -> None:
        if (buffer := self.api.buffers.get(record.event.buffer)) is not None:
            await self._shown(buffer)

    async def _on_view(self, record: EventRecord[ViewCreated]) -> None:
        if (view := self.api.view(record.event.view)) is not None:
            await self._shown(view.buffer)

    async def _shown(self, buffer: Buffer) -> None:
        """A Buffer that had no Client to ask in is shown: ask now."""
        entries = self._explained.get(buffer.id, {}).values()
        if any(isinstance(e, NotStarted) and e.reason is NotStartedReason.NO_CLIENT_TO_ASK for e in entries):
            await self._evaluate(buffer)

    def _on_host(self, record: EventRecord[HostConnected]) -> None:
        for m in self._clients.values():
            if (m.client.key.host == record.event.host and m.host_lost and not m.active
                    and len(m.client.documents)):
                self._launch(m, manual=False)

    async def _on_trust(self, record: EventRecord[WorkspaceTrustChanged]) -> None:
        """Revoked: stop the clients beneath the root and ask again before
        starting them. Trusted: open the Buffers whose servers' roots are
        beneath it that were declined or had no Client to ask."""
        root = record.event.root
        if not record.event.trusted:
            trust_of = self.api.workspaces.trust_of
            for key in [k for k in {*self._clients, *self._allowed} if k.root.is_within(root) and trust_of(k.root) is None]:
                self._allowed.discard(key)
                self._declined.add(key)
                if (m := self._clients.get(key)) is None:
                    continue
                await self._stop(m, "its root is no longer trusted", hold=False)
                for id in m.client.documents.ids():
                    m.client.documents.remove(id)
                    self._explained.setdefault(id, {})[key.server] = NotStarted(
                        key.server, NotStartedReason.UNTRUSTED_DECLINED, root=key.root)
            return
        waiting = (NotStartedReason.UNTRUSTED_DECLINED, NotStartedReason.NO_CLIENT_TO_ASK)
        for buffer in self.api.buffers.all(unlisted=True):
            entries = self._explained.get(buffer.id, {}).values()
            if any(isinstance(e, NotStarted) and e.reason in waiting and e.root is not None
                   and e.root.is_within(root) for e in entries):
                await self._evaluate(buffer)

    def _on_setting(self, record: EventRecord[SettingChanged]) -> None:
        if record.event.setting.name != SETTINGS.name:
            return
        for m in self._clients.values():
            if m.client.state is ClientState.RUNNING:
                settings = server_requests.settings(self.api, m.client)
                if settings != m.sent_settings:
                    m.sent_settings = settings
                    m.client.notify("workspace/didChangeConfiguration", {"settings": settings})


class _FeatureSubscription:
    def __init__(self, features: list[Feature], feature: Feature) -> None:
        self._features = features
        self._feature = feature

    def cancel(self) -> None:
        if self._feature in self._features:
            self._features.remove(self._feature)


async def _root(host: Host, spec: ServerSpec, start: Location,
                top: Location | None) -> tuple[Location, bool] | None:
    """With a Workspace root ``top``: the nearest directory from ``start``
    up to it holding a marker, else ``top``. Without one: ``start`` for a
    single-file server (True), else None."""
    if top is not None:
        return (await _marked(host, spec, start, top) or top), False
    return (start, True) if spec.single_file else None


async def _marked(host: Host, spec: ServerSpec, start: Location, top: Location | None) -> Location | None:
    """The nearest directory from ``start`` up to ``top`` (else up to the
    Host's root) holding one of ``spec.root_markers``. The Host's root and
    directories holding its home never count, nor does anything above them."""
    path: PurePosixPath = start.path
    while not too_broad(path, host.home):
        for marker in spec.root_markers:
            try:
                await host.stat(path / marker)
                return Location(start.host, path)
            except (OSError, ValueError):
                pass
        if top is not None and path == top.path:
            return None
        path = path.parent
    return None


def root_path(root: Location) -> ScopePath:
    """``directory(root)``'s Scope path: it and its ancestors, then GLOBAL."""
    path, refs = root.path, []
    while True:
        refs.append(directory(root.host, path))
        if path == path.parent:
            return (*refs, GLOBAL)
        path = path.parent
