"""``AgentSessions`` (runtime/agent_sessions.py): the conversations kelpye runs,
their agent processes and their kept record. What makes a session live, and
those from outside, are ``core/agents.py``'s.

- An agent process is an ``_Conn``, one per Agent Server and Host, shared
  by the live sessions using it and stopped when none does, or when every
  one of them has been idle for ``agent.idle_seconds``. Its exit only
  detaches them: they stay live, grants and all, and the next
  prompt starts a process again, with a new launch token
  (``AgentManager.set_process``), and reopens the ACP session without replay.
- ``live`` ends with ``stop``, ``session-stop`` (both ``session_ended``), or at exit.
- Turns run in core tasks, so a Reload never interrupts one. Messages
  queued behind them wait here too: a Prompt was built for one ``Live``'s
  grants, so none outlives it.
- The record (``store.py``) is written when a turn ends, and otherwise at
  most every ``FLUSH_SECONDS``, so streamed chunks coalesce.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from kelpye.implementations.conversations.backend import (
    BackendConnection,
    BackendSession,
    ToolPatch,
)
from kelpye.implementations.conversations.checkpoints import CheckpointFailed, Checkpoints
from kelpye.implementations.conversations.files import FilesOf
from kelpye.implementations.conversations.model import ConversationModel, FilesUndo, Place
from kelpye.implementations.conversations.restoring import PathChange
from kelpye.implementations.conversations.store import (
    SessionStore,
    entry_record,
    head_record,
    header,
    turn_record,
)
from kelpye.implementations.core.agent_permissions import Use
from kelpye.implementations.core.owners import actor
from kelpye.implementations.core.registrar import RegistrarImpl
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.hosts.host import Host, HostError
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.agent import DetachReason, TurnEnded, TurnStarted
from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS, PermissionDenied
from kelpye.interfaces.runtime.agent_sessions import (
    MAX_QUEUED,
    AcpPage,
    AgentCommand,
    AgentOption,
    AgentServer,
    AgentSessionInfo,
    AgentSessions,
    CantGoBack,
    Entry,
    EntryId,
    EntryKind,
    FileAction,
    FileCheckpoint,
    FilePlan,
    ForkPoint,
    LaunchRefusal,
    LaunchRefused,
    McpOffer,
    McpServer,
    McpUnavailable,
    NoticeLevel,
    PermissionAsk,
    PermissionOutcome,
    PlanItem,
    Prompt,
    PromptId,
    Queued,
    QueueFull,
    Restored,
    SessionBusy,
    SessionChanged,
    SessionId,
    SessionState,
    SessionUpdate,
    StopReason,
    ToolCall,
    ToolKind,
    ToolStatus,
    TreeId,
    Turn,
    TurnId,
    Usage,
    UserMessage,
    bridge_server,
    clean_title,
    permission_of,
)
from kelpye.interfaces.runtime.events import (
    BufferSaved,
    EventId,
    EventRecord,
    LoadEnded,
    SettingChanged,
    WorkspaceTrustChanged,
)
from kelpye.interfaces.runtime.requirement import RequirementChanged
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.ui.client import default_state_dir
from kelpye.interfaces.ui.notification import Level

if TYPE_CHECKING:
    from kelpye.implementations.core.agents import LiveSession
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.conversations")

FLUSH_SECONDS = 2.0
CHECKPOINT_SECONDS = 10.0
"""How long a turn waits for the checkpoint of its files."""
CONTEXT_META = "io.github.anotherdish.kelpye/llm-context"
"""The prompt's ``_meta`` key for the LLM Context id (reverse-DNS, per ACP's extensibility rules)."""
TRACEPARENT_META = "traceparent"
"""W3C Trace Context, sent while profiling so an agent's own traces can join kelpye's."""
_BUSY = frozenset({SessionState.STARTING, SessionState.RUNNING, SessionState.NEEDS_YOU})
_ACP = {p.name: p for p in ACP_PERMISSIONS}

type Resolved = tuple[ResolvedProgram, AgentServer]
type Launch = Callable[[Host, Sequence[str], Mapping[str, str], PurePosixPath, str], Awaitable[BackendConnection]]


async def _acp_launch(host: Host, argv: Sequence[str], env: Mapping[str, str], cwd: PurePosixPath,
                      server: str) -> BackendConnection:
    from kelpye.implementations.acp.launch import launch

    return await launch(host, argv, env, cwd, server=server)


class _Conn:
    """One agent process and the sessions using it."""

    def __init__(self, key: tuple[str, HostId], backend: BackendConnection, program: ResolvedProgram) -> None:
        self.key = key
        self.backend = backend
        self.program = program  # revoking the trust of a root holding its real path stops it
        self.users: set[SessionId] = set()
        self.idle: asyncio.TimerHandle | None = None
        self.stopping = False


@dataclass
class _Record:
    """What of a session is in its file."""

    written: bool = False
    full: bool = False
    size: int = 0
    title: str | None = None
    trusted: bool = False
    place: Place = field(default_factory=Place)
    entries: dict[EntryId, Entry] = field(default_factory=dict)
    turns: dict[TurnId, Turn] = field(default_factory=dict)


@dataclass(frozen=True)
class _Waiting:
    id: PromptId
    prompt: Prompt
    cause: EventId | None


class _Session:
    """One session's model and what runs it; the backend's sink for its session."""

    def __init__(self, manager: AgentSessionsImpl, model: ConversationModel) -> None:
        self.manager = manager
        self.model = model
        self.seq = 0
        self.live: LiveSession | None = None
        self.conn: _Conn | None = None
        self.backend: BackendSession | None = None
        self.task: asyncio.Task[None] | None = None
        self.ending: asyncio.Task[None] | None = None  # its last Agent Session's turn and process, stopping
        self.asks: set[asyncio.Task[PermissionOutcome]] = set()
        self.lock = asyncio.Lock()
        self.epoch = 0  # counts its stops, so an ``_open`` under way sees one
        self.record = _Record()
        self.no_bridge_told = False
        self.problems_told: set[str] = set()  # why offered MCP servers were missing when last opened
        self.no_checkpoint_told = False
        self.queue: list[_Waiting] = []
        self.opening: list[tuple[str, bool]] | None = None  # cursors named while its session is opened
        self.root: PurePosixPath | None = None  # what its checkpoints hold
        self.saved: set[PurePosixPath] = set()  # by others, while its turn runs
        self.shared = False  # another session's turn ran in the same root meanwhile
        self.prompted = asyncio.Event()  # the running turn's prompt went to the agent
        self.cancelled = False
        self.advance = False  # send the next one queued however the turn ends

    # --- BackendSink -------------------------------------------------------------------------

    def message(self, kind: EntryKind, text: str, message_id: str | None = None) -> None:
        if kind is EntryKind.USER_MESSAGE and self.model.turn is not None:
            return  # kelpye recorded the prompt itself, without its context
        self.model.message(kind, text, message_id)

    def tool(self, patch: ToolPatch) -> None:
        self.model.tool(patch)

    def plan(self, items: Sequence[PlanItem]) -> None:
        self.model.plan(items)

    def notice(self, level: NoticeLevel, text: str) -> None:
        self.model.notice(level, text)

    def info(self, *, title: str | None = None, options: Sequence[AgentOption] | None = None,
             commands: Sequence[AgentCommand] | None = None, usage: Usage | None = None) -> None:
        changes: dict[str, object] = {}
        if title is not None and (cleaned := clean_title(title)):
            changes["title"] = cleaned
        if options is not None:
            changes["options"] = tuple(options)
        if commands is not None:
            changes["commands"] = tuple(commands)
        if usage is not None:
            changes["usage"] = usage
        if changes:
            self.model.set_info(**changes)

    def cursor(self, id: str, can_fork: bool) -> None:
        if self.opening is not None:  # its session has no name here yet
            self.opening.append((id, can_fork))
        elif self.backend is not None:
            self.model.cursor(ForkPoint(self.backend.acp_session, id), can_fork)

    async def ask(self, call_id: str, args: Mapping[str, object], *, kelpye_tool: bool) -> PermissionOutcome:
        return await self.manager._ask(self, call_id, args, kelpye_tool)


def _restored(done: Restored) -> str:
    failed = dict(done.failed)
    kept = (FileAction.REVIEW, FileAction.LEAVE)
    changed = [c for c in done.changes if c.action not in kept and c.location not in failed]
    lines = [f"Files put back: {len(changed)}"]
    lines += [f"  {c.action.value} {clean_title(str(c.location.path), 1000)}" for c in changed]
    lines += [f"  not {clean_title(str(c.location.path), 1000)}: {failed.get(c.location, c.why)}"
              + (" (to review)" if c.action is FileAction.REVIEW else "")
              for c in done.changes if c.action in kept or c.location in failed]
    return "\n".join(lines)


def _message(prompt: Prompt) -> UserMessage:
    return UserMessage(prompt.text, prompt.context, prompt.context_titles, prompt.mentions)


class _Watcher:
    """A ``watch`` reader's pending updates, merged per session."""

    def __init__(self) -> None:
        self.pending: dict[SessionId, SessionUpdate] = {}
        self.wake = asyncio.Event()

    def put(self, update: SessionUpdate) -> None:
        id = update.info.id
        old = self.pending.pop(id, None)
        if old is not None and not update.removed:
            entries = {e.id: e for e in old.entries} | {e.id: e for e in update.entries}
            turns = {t.id: t for t in old.turns} | {t.id: t for t in update.turns}
            update = replace(update, entries=tuple(entries.values()), turns=tuple(turns.values()))
        self.pending[id] = update
        self.wake.set()


class AgentSessionsImpl(AgentSessions):
    def __init__(self, core: Core) -> None:
        self.core = core
        self.launch: Launch = _acp_launch
        self._sessions: dict[SessionId, _Session] = {}
        self._removed: dict[SessionId, SessionUpdate] = {}
        self._conns: dict[tuple[str, HostId], _Conn] = {}
        self._conn_locks: dict[tuple[str, HostId], asyncio.Lock] = {}
        self._watchers: set[_Watcher] = set()
        self._seq = 0
        self._store: SessionStore | None = None
        self._loaded = False
        self._flush_at: asyncio.TimerHandle | None = None
        self._prompts = count(1)
        self._files = FilesOf(core, lambda: set(self._sessions))
        registrar = RegistrarImpl(core, core.owner, GLOBAL)
        registrar.subscribe(WorkspaceTrustChanged, self._trust_changed)
        registrar.subscribe(BufferSaved, self._saved)
        self._offers: dict[str, McpOffer] = {}
        self._told_outdated: set[tuple[SessionId, tuple[str, ...]]] = set()
        for changed in (SettingChanged, RequirementChanged, LoadEnded):
            registrar.subscribe(changed, self._tell_outdated)

    # --- reading ---------------------------------------------------------------------------

    def servers(self) -> Sequence[str]:
        return list(self.core.settings.get(core_settings.AGENT_SERVERS))

    def live(self) -> Sequence[AgentSessionInfo]:
        return [s.info for s in self.core.agents.sessions]

    def all(self) -> Sequence[AgentSessionInfo]:
        self._load()
        outside = [s.info for s in self.core.agents.sessions if s.id not in self._sessions]
        return sorted([*(s.model.info() for s in self._sessions.values()), *outside], key=lambda i: i.updated,
                      reverse=True)

    def get(self, id: SessionId) -> AgentSessionInfo | None:
        self._load()
        live = next((s for s in self.core.agents.sessions if s.id == id), None)
        return live.info if live is not None else self.conversing(id)

    def conversing(self, id: SessionId) -> AgentSessionInfo | None:
        """``get``, for one whose conversation is here."""
        s = self._sessions.get(id)
        return s.model.info() if s is not None else None

    def of_source(self, source: str) -> AgentSessionInfo | None:
        return next((s.info for s in self.core.agents.sessions
                     if source == s.owner.name or source.startswith(f"{s.owner.name}:")), None)

    def read(self, id: SessionId) -> SessionUpdate | None:
        self._load()
        s = self._sessions.get(id)
        return s.model.snapshot(s.seq) if s is not None else None

    async def watch(self, since: int = 0) -> AsyncIterator[SessionUpdate]:
        self._load()
        watcher = _Watcher()
        self._watchers.add(watcher)
        try:
            for t in sorted(self._sessions.values(), key=lambda t: t.seq):
                if t.seq > since:
                    yield t.model.snapshot(t.seq)
            for gone in list(self._removed.values()):
                if gone.seq > since:
                    yield gone
            while True:
                while watcher.pending:
                    yield watcher.pending.pop(next(iter(watcher.pending)))
                watcher.wake.clear()
                await watcher.wake.wait()
        finally:
            self._watchers.discard(watcher)

    # --- changing --------------------------------------------------------------------------

    async def start(self, server: str, *, directory: Location) -> AgentSessionInfo:
        self._refuse_agent("start")
        return await self._make(server, directory, None)

    async def adopt(self, server: str, acp_session: str, *, directory: Location) -> AgentSessionInfo:
        self._refuse_agent("adopt")
        return await self._make(server, directory, acp_session)

    async def _make(self, server: str, directory: Location, acp_session: str | None) -> AgentSessionInfo:
        if server not in self.core.settings.get(core_settings.AGENT_SERVERS):
            raise LaunchRefused(LaunchRefusal.UNKNOWN_SERVER, f"{server!r:.40} isn't in agent.servers")
        agreed = await self._agreed(server, directory)
        session = self._add(ConversationModel(SessionId("s" + secrets.token_hex(6)), server, directory, time.time(),
                                              self._changed, acp_session=acp_session))
        with self.core.tracer.span("agent.session.start", owner="core", event=None):
            await self._open(session, replay=acp_session is not None, agreed=agreed)
        return session.model.info()

    async def resume(self, id: SessionId) -> AgentSessionInfo:
        self._refuse_agent("resume")
        session = self._session(id)
        await self._open(session)
        return session.model.info()

    async def _agreed(self, server: str, directory: Location) -> Resolved | None:
        """Ask before running ``server`` in an untrusted Workspace the user didn't
        choose as Current: what they agreed to start. None: nothing to ask."""
        workspace = await self._must_ask(directory)
        if workspace is None:
            return None
        return await self.core.agents.resolve_server(server, await self.core.hosts.get(directory.host), workspace,
                                                     ask=True)

    async def _must_ask(self, directory: Location) -> Workspace | None:
        """The untrusted Workspace ``directory`` lies in, unless the user made it Current."""
        workspace = await self._untrusted(directory)
        client = self.core.clients.active()
        return None if client is not None and client.context.workspace == workspace else workspace

    async def _untrusted(self, directory: Location) -> Workspace | None:
        workspaces = self.core.workspaces
        with contextlib.suppress(HostError, OSError):
            await workspaces.discover(directory)
        workspace = workspaces.workspace_of(directory)
        return workspace if workspace is not None and not workspaces.is_trusted(workspace) else None

    async def submit(self, id: SessionId, prompt: Prompt, *, cause: EventId | None, now: bool = False) -> TurnId | None:
        self._refuse_agent("submit to")
        session = self._session(id)
        with self.core.tracer.span("agent.session.submit", owner="core", event=cause):
            self._refuse_foreign(session, prompt)
            if not self._busy(session):
                await self._open(session)
                self._refuse_foreign(session, prompt)
                if not self._busy(session):  # another message may have come first
                    return self._begin(session, prompt, cause)
            if len(session.queue) >= MAX_QUEUED:
                raise QueueFull(f"{MAX_QUEUED} messages already wait in session {id}")
            waiting = _Waiting(PromptId(f"q{next(self._prompts)}"), prompt, cause)
            self._queue(session, [*session.queue, waiting])
            if now:
                await self.send_now(id, waiting.id)
        return None

    @staticmethod
    def _refuse_foreign(session: _Session, prompt: Prompt) -> None:
        """Another Agent Session's grants let ``prompt``'s context in, so it isn't this one's to have."""
        now = session.live.owner.name if session.live is not None else None
        if prompt.built_for is not None and prompt.built_for != now:
            raise SessionChanged(f"session {session.model.id} isn't live as when its message was built")

    async def send_now(self, id: SessionId, queued: PromptId | None = None) -> None:
        self._refuse_agent("submit to")
        session = self._session(id)
        w = next((w for w in session.queue if queued is None or w.id == queued), None)
        if w is None:
            raise KeyError(f"session {id} has no such message queued")
        rest = [x for x in session.queue if x is not w]
        backend, live, task = session.backend, session.live, session.task
        if task is not None and backend is not None and not w.prompt.command:
            self._queue(session, rest)  # the turn may end meanwhile, and send the next
            await session.prompted.wait()
            if session.live is not live:  # it was stopped, and its queue with it
                self._give_up(session, [w])
                return
            with self.core.tracer.span("agent.session.steer", owner="core", event=w.cause):
                taken = await backend.steer(w.prompt.parts)
            if taken:
                session.model.add(_message(w.prompt))
                return
            if session.live is not live:  # it ended, and its queue with it
                self._give_up(session, [w])
                return
            rest = session.queue
        self._queue(session, [w, *rest])
        if session.task is None:
            await self._send_next(session)
            return
        if session.task is task:
            self.cancel(id)
        session.advance = True

    def unqueue(self, id: SessionId, queued: PromptId) -> Prompt | None:
        self._refuse_agent("change the queue of")
        session = self._session(id)
        w = next((w for w in session.queue if w.id == queued), None)
        if w is None:
            return None
        self._queue(session, [x for x in session.queue if x is not w])
        return w.prompt

    def cancel(self, id: SessionId) -> bool:
        self._refuse_agent("cancel")
        session = self._session(id)
        session.advance = False
        if session.task is None:
            return False
        session.cancelled = True
        for ask in list(session.asks):
            ask.cancel()
        if session.backend is not None:
            self.core.spawn_detached(session.backend.cancel(), name=f"session {id} cancel")
        return True

    def can_go(self, id: SessionId, turn: TurnId | None) -> bool:
        model = self._session(id).model
        return (turn is None or turn in model.turns) and model.can_go(turn)

    def go(self, id: SessionId, turn: TurnId | None) -> None:
        session = self._session(id)
        model = session.model
        if turn is not None and turn not in model.turns:
            raise KeyError(f"session {id} has no turn {turn!r:.40}")
        self._refuse_busy(session)
        if turn == model.head:
            return
        if not model.can_go(turn):
            raise CantGoBack(f"{model.server} can't continue from there: it named no place to branch from")
        backend = session.backend
        self._detach(session, stay=True)
        model.set_info(head=turn, usage=None)
        if backend is not None:
            self.core.spawn_detached(backend.close(), name=f"session {id} branch left")

    def _refuse_busy(self, session: _Session) -> None:
        if self._busy(session) or session.lock.locked():
            raise CantGoBack("its turn is still running: cancel it first" if self._busy(session) else
                             "its files are being restored")

    async def plan_files(self, id: SessionId, turn: TurnId | None, *, undo: bool = False) -> FilePlan:
        session = self._session(id)
        self._refuse_busy(session)
        with self.core.tracer.span("agent.session.files.plan", owner="core"):
            store, _, changes = await self._work_out(session, turn, undo)
        return self._files.plan(session.model, turn, undo, store.root, changes)

    async def restore_files(self, plan: FilePlan) -> Restored:
        session = self._session(plan.session)
        self._refuse_busy(session)
        model = session.model
        async with session.lock:  # a message sent meanwhile waits for the files
            with self.core.tracer.span("agent.session.files.restore", owner="core") as span:
                store, before, changes = await self._work_out(session, plan.to, plan.undo)
                done = await self._files.restore(store, model, changes)
                span.set("files", len(changes))
                span.set("failed", len(done.failed))
                to = model.undo.files_at if plan.undo and model.undo is not None else plan.to
                try:
                    undo = FilesUndo(before, await store.capture(model.id, "restored"), model.files_at)
                except CheckpointFailed as e:
                    log.warning("the restore of session %s can't be undone: %s", model.id, e)
                    undo = None
                model.moved_files(model.files_at if done.failed else to, undo)
                if done.changes:
                    model.notice(NoticeLevel.WARNING if done.failed else NoticeLevel.INFO, _restored(done))
        return done

    async def _work_out(self, session: _Session, turn: TurnId | None,
                        undo: bool) -> tuple[Checkpoints, TreeId, list[PathChange]]:
        """Capture the files, and work out what becomes of them."""
        model = session.model
        if turn is not None and turn not in model.turns:
            raise KeyError(f"session {model.id} has no turn {turn!r:.40}")
        try:
            store = await self._files.store(model.directory)
            if store is None:
                raise CantGoBack(f"there are no checkpoints of the files in {model.directory.path}")
            steps = await self._files.steps(store, model, turn, undo)
            now = await store.capture(model.id, "before")
            return store, now, await self._files.changes(store, steps, now)
        except CheckpointFailed as e:
            raise CantGoBack(str(e)) from None

    async def diff(self, id: SessionId, turn: TurnId) -> str:
        model = self._session(id).model
        if turn not in model.turns:
            raise KeyError(f"session {id} has no turn {turn!r:.40}")
        files = model.turns[turn].files
        try:
            store = await self._files.store(model.directory)
            if store is None or files is None or files.end is None:
                raise CantGoBack("no checkpoint was taken of that turn")
            return await store.patch(files.start, files.end)
        except CheckpointFailed as e:
            raise CantGoBack(str(e)) from None

    async def stop(self, id: SessionId) -> None:
        own = self.core.agents.session_of(actor())
        if own is None or own.id != id:
            self._refuse_agent("stop other")
        live = next((s for s in self.core.agents.sessions if s.id == id), None)
        if live is not None:
            self.core.agents.close(live, DetachReason.STOPPED)
        if live is not None and not live.launched:
            return
        session = self._session(id)
        if live is None:  # it may be opening, asking first
            session.epoch += 1
            if session.model.state in (SessionState.STARTING, SessionState.FAILED):
                self._give_up(session, session.queue)
                self._state(session, SessionState.ENDED)
        if session.ending is not None:
            await asyncio.wait([session.ending])

    def outdated(self) -> Sequence[AgentSessionInfo]:
        running = [s for s in self._sessions.values()
                   if s.live is not None and s.backend is not None and s.model.directory.host == LOCAL]
        if not running:
            return []
        now = {server.name for server in self._offered()[0]}
        return [s.model.info() for s in running if set(s.model.mcp_servers) != now]

    async def restart(self, id: SessionId) -> Sequence[AgentSessionInfo]:
        self._refuse_agent("restart")
        session = self._session(id)
        if session.live is None:
            raise ValueError(f"session {id} isn't live")
        conn = session.conn
        together = [session] if conn is None else [s for s in self._sessions.values() if s.conn is conn]
        busy = [s.model.info() for s in together if self._busy(s) or s.lock.locked()]
        if busy:
            raise SessionBusy(busy)
        refused: LaunchRefused | None = None
        with self.core.tracer.span("agent.session.restart", owner="core") as span:
            span.set("sessions", len(together))
            if conn is not None:
                await self._stop(conn, None)
            for s in together:
                if s.live is None:
                    continue  # it was stopped meanwhile
                try:
                    await self._open(s)
                except LaunchRefused as e:  # its Notice says so too
                    refused = refused or e
        if refused is not None:
            raise refused
        return [s.model.info() for s in together]

    # --- MCP servers Plugins offer ---------------------------------------------------------

    def offer(self, offer: McpOffer) -> Callable[[], None]:
        """``PluginApi.offer_mcp_server``; the result withdraws it."""
        if offer.name in self._offers:
            raise ValueError(f"an MCP server named {offer.name} is already offered")
        if self.core.settings.find(offer.gate.name) is not offer.gate:
            raise KeyError(f"declare {offer.gate.name} before offering {offer.name}")
        self._offers[offer.name] = offer

        def withdraw() -> None:
            if self._offers.get(offer.name) is offer:
                del self._offers[offer.name]

        return withdraw

    def _offered(self) -> tuple[list[McpServer], list[str]]:
        """The servers now on, and why each other one that is on can't be used."""
        servers: list[McpServer] = []
        problems: list[str] = []
        for o in self._offers.values():
            if not self.core.settings.get(o.gate):
                continue
            try:
                servers.append(replace(o.server(), name=o.name))
            except McpUnavailable as e:
                problems.append(f"{o.name} isn't available to this agent: {e}")
            except Exception as e:  # a Plugin's own code never blocks a launch
                log.exception("the offered MCP server %s failed", o.name)
                problems.append(f"{o.name} isn't available to this agent: it failed with {e!r:.200}")
        return servers, problems

    def _mcp_servers(self, session: _Session, host: Host, token: bytes) -> tuple[list[McpServer], tuple[str, ...]]:
        """What the agent is handed, and the names of the offered ones among them."""
        if host.id == LOCAL:
            offered, problems = self._offered()
        else:
            offered = []
            problems = [f"{o.name} isn't available to this agent: it runs on the Host {host.id}"
                        for o in self._offers.values() if self.core.settings.get(o.gate)]
        for problem in problems:
            if problem not in session.problems_told:
                session.model.notice(NoticeLevel.WARNING, problem)
        session.problems_told = set(problems)
        return [*self._bridge(session, host, token), *offered], tuple(s.name for s in offered)

    def _tell_outdated(self, r: EventRecord[Any]) -> None:
        """Tell the user which running agents a change doesn't reach until they restart."""
        if self.core.plugins.reloading and not isinstance(r.event, LoadEnded):
            return  # offers and Settings are still coming back
        outdated = self.outdated()
        now = {(i.id, i.need_conversation().mcp_servers) for i in outdated}
        if outdated and now != self._told_outdated:
            on = {server.name for server in self._offered()[0]}
            kept = sorted({name for _, names in now for name in names if name not in on})
            who = ", ".join(i.label for i in outdated)[:1000]
            self.core.notifications.notify(
                self.core.owner, f"Until session-restart, {who} " + (
                    f"can still use {', '.join(kept)}" if kept else f"can't use {', '.join(sorted(on))}"),
                Level.WARNING if kept else Level.INFO, key="mcp-outdated")
        self._told_outdated = now

    async def delete(self, id: SessionId) -> None:
        self._refuse_agent("delete")
        session = self._session(id)
        await self.stop(id)
        model = session.model
        if model.tips and (model.server, model.directory.host) not in self._conns \
                and await self._must_ask(model.directory) is not None:
            log.warning("left the agent's sessions of session %s: deleting them would run it in an untrusted Workspace", id)
        elif model.tips:
            try:
                host = await self.core.hosts.get(model.directory.host)
                conn = await self._acquire(model.server, host, model.directory)
                try:
                    for acp_session in list(model.tips):
                        try:
                            await conn.backend.delete(acp_session)
                        except Exception as e:  # the agent's refusal of one keeps none of the others
                            log.warning("deleting the agent's session %s of session %s failed: %s", acp_session, id, e)
                finally:
                    await self._release(conn)
            except (LaunchRefused, OSError, HostError, RuntimeError) as e:
                log.warning("deleting the agent's sessions of session %s failed: %s", id, e)
        await self.stop(id)  # again: a message may have resumed it meanwhile
        if self._sessions.pop(id, None) is None:
            return  # deleted twice at once
        self._store_of().remove(id)
        if any(t.files is not None for t in model.turns.values()):
            self.core.spawn_detached(self._files.drop(model), name=f"session {id} checkpoints dropped")
        self._seq += 1
        gone = SessionUpdate(self._seq, replace(model.info(), state=SessionState.ENDED), removed=True)
        self._removed[id] = gone
        self._tell(gone)

    async def set_option(self, id: SessionId, option: str, value: str | bool) -> None:
        self._refuse_agent("set options of")
        session = self._session(id)
        if option not in {o.id for o in session.model.options}:
            raise KeyError(f"session {id} has no option {option!r:.40}")
        if session.backend is None and session.live is not None:  # it went to another branch
            await self._open(session)
        if session.backend is None:
            raise RuntimeError(f"session {id} isn't open")
        await session.backend.set_option(option, value)

    async def kept_by(self, server: str, *, directory: Location, cursor: str | None = None) -> AcpPage:
        self._refuse_agent("list sessions of")
        agreed = await self._agreed(server, directory)
        host = await self.core.hosts.get(directory.host)
        conn = await self._acquire(server, host, directory, agreed)
        try:
            return await conn.backend.list(directory.path, cursor)
        finally:
            await self._release(conn)

    # --- the core's side -------------------------------------------------------------------

    async def shutdown(self) -> None:
        """The core is closing: end every turn, write every record, stop every agent."""
        for session in list(self._sessions.values()):
            if session.task is not None:
                session.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await session.task
            self._give_up(session, session.queue)
        for conn in list(self._conns.values()):
            await self._stop(conn, None)
        if self._flush_at is not None:
            self._flush_at.cancel()
        self._flush()

    def _refuse_agent(self, what: str) -> None:
        who = actor()
        if who is not None and who.agent_session:
            raise PermissionError(f"{who.label or who.name} is an Agent Session and can't {what} Agent Sessions")

    def _session(self, id: SessionId) -> _Session:
        self._load()
        session = self._sessions.get(id)
        if session is None:
            if (live := next((s for s in self.core.agents.sessions if s.id == id), None)) is not None:
                live.info.need_conversation()
            raise KeyError(f"no session {id!r:.40}")
        return session

    def _add(self, model: ConversationModel) -> _Session:
        self._load()
        session = self._sessions[model.id] = _Session(self, model)
        self._changed(model, (), ())
        return session

    def _state(self, session: _Session, state: SessionState) -> None:
        session.model.set_info(state=state)
        conn = session.conn
        if state in _BUSY and conn is not None and conn.idle is not None:
            conn.idle.cancel()
            conn.idle = None

    # --- the queue -----------------------------------------------------------------------------

    def _busy(self, session: _Session) -> bool:
        return session.task is not None or session.model.state in _BUSY

    def _queue(self, session: _Session, queue: Sequence[_Waiting]) -> None:
        session.queue = list(queue)
        session.model.set_info(queue=tuple(Queued(w.id, w.prompt.text) for w in queue))

    def _give_up(self, session: _Session, waiting: Sequence[_Waiting]) -> None:
        """Say that ``waiting`` won't be sent: nothing the user wrote just disappears."""
        waiting = list(waiting)
        self._queue(session, [w for w in session.queue if w not in waiting])
        for w in waiting:
            session.model.notice(NoticeLevel.WARNING, f"Not sent, as the session ended: {w.prompt.text}")

    def _advance(self, session: _Session) -> None:
        if session.queue and not self._busy(session) and self._sessions.get(session.model.id) is session:
            self.core.spawn_detached(self._send_next(session), name=f"session {session.model.id} next message")

    async def _send_next(self, session: _Session) -> None:
        """Send the next message queued, unless a turn runs first."""
        if not session.queue:
            return
        try:
            await self._open(session)
        except LaunchRefused:
            return  # its Notice says why, or it was stopped
        if session.queue and not self._busy(session):
            w = session.queue[0]
            self._queue(session, session.queue[1:])
            self._begin(session, w.prompt, w.cause)

    def _begin(self, session: _Session, prompt: Prompt, cause: EventId | None) -> TurnId:
        """Start a turn of an open, idle session."""
        model, live, backend = session.model, session.live, session.backend
        assert live is not None and backend is not None
        turn = Turn(TurnId(f"u{len(model.turns) + 1}"), time.time(), context=prompt.context, cause=cause,
                    parent=model.head, acp_session=backend.acp_session, files_from=model.files_at)
        session.saved.clear()
        session.prompted.clear()
        session.cancelled = session.shared = False
        model.begin(turn)
        model.add(_message(prompt))
        live.turn = turn.id
        self._state(session, SessionState.RUNNING)
        started = self.core.publish(
            TurnStarted(scope=GLOBAL_PATH, session=model.id, turn=turn.id,
                        context=prompt.context), source=live.owner.name, cause=cause)
        task = session.task = self.core.spawn_detached(self._run(session, backend, turn.id, prompt, started),
                                                       name=f"session {model.id} turn {turn.id}")

        def unrun(_: asyncio.Task[None]) -> None:
            if session.task is task:  # cancelled before ``_run`` began, so it ended nothing
                self._turn_ended(session, live, turn.id, StopReason.DISCONNECTED)

        task.add_done_callback(unrun)
        return turn.id

    # --- opening and processes ---------------------------------------------------------------

    async def _open(self, session: _Session, *, replay: bool = False, agreed: Resolved | None = None) -> None:
        """Make ``session`` live, with an agent process and its ACP session. One whose Workspace
        was trusted when it last ran, and isn't now, asks first. A ``stop`` since the call
        refuses it (``STOPPED``), however far it got."""
        epoch = session.epoch
        async with session.lock:
            self._refuse_stopped(session, epoch)
            if session.backend is not None:
                return
            model = session.model
            agents = self.core.agents
            before = session.live
            conn: _Conn | None = None
            backend: BackendSession | None = None
            held, options, queued = session.conn, model.options, bool(session.queue)
            session.opening = []
            self._state(session, SessionState.STARTING)
            try:
                host = await self.core.hosts.get(model.directory.host)
                if session.live is None or session.live.closed:
                    untrusted = await self._untrusted(model.directory)
                    if untrusted is not None and model.trusted:
                        agreed = await agents.resolve_server(model.server, host, untrusted, ask=True)
                    self._refuse_stopped(session, epoch)
                    session.live = agents.launch_session(model.server, model.id, model.directory, actor=actor()).session
                    model.trusted = untrusted is None or self.core.workspaces.is_trusted(untrusted)  # by that answer
                    model.set_info(live=session.live.live)
                live = session.live
                conn = await self._acquire(model.server, host, model.directory, agreed)
                conn.users.add(model.id)  # at once: whoever used it last may be releasing it
                self._refuse_stopped(session, epoch)
                token = agents.set_process(live, conn.backend.pid if host.id == LOCAL else None)
                mcp, offered = self._mcp_servers(session, host, token)
                backend = await self._opened(session, conn, mcp, replay=replay)
                self._refuse_stopped(session, epoch)
                session.backend, session.conn = backend, conn
                model.opened(backend.acp_session)
                cursors, session.opening = session.opening, None
                for cursor, can_fork in cursors:
                    model.cursor(ForkPoint(backend.acp_session, cursor), can_fork)
                model.set_info(capabilities=conn.backend.capabilities, mcp_servers=offered)
                if held is conn:  # the same agent, another branch: its options are the session's
                    await self._keep_options(session, backend, options)
                    self._refuse_stopped(session, epoch)
                    if session.backend is not backend:
                        raise RuntimeError("its process ended")
            except BaseException as e:
                self._not_opened(session, backend, conn)
                live, session.live = session.live, None
                failed = isinstance(e, (LaunchRefused, RuntimeError, OSError, HostError))
                if session.epoch != epoch:  # ``stop`` said so already; what was sent since goes to a new Live
                    self._state(session, SessionState.ENDED)
                    self._advance(session)
                elif not failed and live is not None and live is before and not live.closed:
                    session.live = live  # cancelled while only its process was started again
                    self._state(session, SessionState.IDLE)
                    self._give_up(session, session.queue)
                else:
                    model.set_info(live=None)
                    if live is not None and not live.closed:
                        agents.close(live, DetachReason.LAUNCH_FAILED)
                    if failed:
                        model.notice(NoticeLevel.ERROR, f"{model.server} couldn't be started: {e}")
                    self._state(session, SessionState.FAILED if failed else SessionState.ENDED)
                    self._give_up(session, session.queue)
                if not failed or isinstance(e, LaunchRefused):
                    raise
                raise LaunchRefused(LaunchRefusal.PROTOCOL, str(e)) from None
            finally:
                session.opening = None
            self._state(session, SessionState.IDLE)
            self._idle(conn)
            self.core.spawn_detached(self._files.warm(model.directory), name=f"session {model.id} files taken in")
            if not queued:
                self._advance(session)  # what was queued meanwhile, unless the caller sends something first

    async def _opened(self, session: _Session, conn: _Conn, mcp: Sequence[McpServer], *,
                      replay: bool) -> BackendSession:
        """The ACP session the conversation continues in, as far as the agent can: reopened, forked or new."""
        model, agent, cwd = session.model, conn.backend, session.model.directory.path
        if model.head is None and not replay and not model.replayed:
            model.tips = {s: tip for s, tip in model.tips.items() if tip is not None}  # empty, and agents don't keep those
        ended_here, fork = model.session_at(model.head), model.fork_at(model.head)
        if replay and not agent.can_load:
            raise RuntimeError(f"{model.server} can't load its sessions")
        if ended_here is not None and (replay or agent.can_resume or agent.can_load):
            return await agent.reopen(ended_here, cwd, mcp, session, replay=replay)
        if fork is not None:
            return await agent.fork(fork, cwd, mcp, session)
        if model.head is not None or model.replayed:
            model.notice(NoticeLevel.WARNING, f"{model.server} can't reopen its earlier session, so this "
                                              "conversation continues in a new one without that context.")
        return await agent.new(cwd, mcp, session)

    def _not_opened(self, session: _Session, backend: BackendSession | None, conn: _Conn | None) -> None:
        """Let go of what an ``_open`` that didn't finish holds."""
        if backend is not None:
            backend.detach()
        session.backend = session.conn = None
        if conn is None:
            return
        conn.users.discard(session.model.id)

        async def let_go() -> None:
            if backend is not None and not conn.stopping:
                with contextlib.suppress(Exception):  # noqa: BLE001 - the agent's, and it is left anyway
                    await backend.close()
            await self._release(conn)

        self.core.spawn_detached(let_go(), name=f"session {session.model.id} not opened")

    def _refuse_stopped(self, session: _Session, epoch: int) -> None:
        if session.epoch != epoch:
            raise LaunchRefused(LaunchRefusal.STOPPED, "it was stopped meanwhile")

    async def _keep_options(self, session: _Session, backend: BackendSession, wanted: Sequence[AgentOption]) -> None:
        now = {o.id: o.value for o in session.model.options}
        for o in wanted:
            if o.id in now and now[o.id] != o.value:
                try:
                    await backend.set_option(o.id, o.value)
                except Exception as e:  # the agent's refusal, in whatever form
                    session.model.notice(NoticeLevel.WARNING, f"{o.name} is no longer {o.value}: {e}")

    def _bridge(self, session: _Session, host: Host, token: bytes) -> list[McpServer]:
        socket = self.core.socket
        if host.id == LOCAL and socket is not None:
            return [bridge_server(socket, token)]
        if not session.no_bridge_told:
            session.no_bridge_told = True
            why = (f"it runs on the Host {host.id}" if host.id != LOCAL else "this kelpye isn't serving its socket")
            session.model.notice(NoticeLevel.WARNING, f"kelpye's tools aren't available to this agent: {why}.")
        return []

    async def _acquire(self, server: str, host: Host, cwd: Location, agreed: Resolved | None = None) -> _Conn:
        """The process running ``server`` on ``host``, started with what was ``agreed`` to if it isn't running."""
        key = (server, host.id)
        workspaces = self.core.workspaces
        workspace = workspaces.workspace_of(cwd)
        async with self._conn_locks.setdefault(key, asyncio.Lock()):
            conn = self._conns.get(key)
            if conn is not None and not conn.stopping:
                if conn.idle is not None:
                    conn.idle.cancel()
                    conn.idle = None
                return conn
            program, entry = agreed if agreed is not None else await self.core.agents.resolve_server(
                server, host, workspace)
            backend = await self.launch(host, program.argv, entry.env, cwd.path, "kelpye")
            conn = self._conns[key] = _Conn(key, backend, program)
            self.core.spawn_detached(self._follow(conn), name=f"agent {server} on {host.id}")
            return conn

    async def _trust_changed(self, record: EventRecord[WorkspaceTrustChanged]) -> None:
        """Trust revoked: stop each agent process whose program lies beneath the root."""
        e = record.event
        if e.trusted:
            return
        try:
            host = await self.core.hosts.get(e.root.host)
            roots = {e.root.path, await host.realpath(e.root.path)}
        except (OSError, HostError):
            return
        for conn in list(self._conns.values()):
            real = Location(conn.key[1], conn.program.real)
            if (conn.key[1] == e.root.host and any(real.path.is_relative_to(r) for r in roots)
                    and self.core.workspaces.trust_of(real) is None):
                await self._stop(conn, f"{conn.key[0]} was stopped: its program {conn.program.real} is in "
                                       f"{e.root.uri()}, no longer trusted.")

    async def _follow(self, conn: _Conn) -> None:
        reason = await conn.backend.closed()
        if not conn.stopping:
            await self._stop(conn, f"{conn.key[0]}'s process ended ({reason}); the next prompt starts it again.")

    async def _release(self, conn: _Conn) -> None:
        """A use of ``conn`` ended: stop it unless an open session uses it."""
        if not conn.users and not conn.stopping:
            await self._stop(conn, None)

    async def _stop(self, conn: _Conn, notice: str | None) -> None:
        """Stop ``conn``'s process. Its sessions stay open; their turns end ``DISCONNECTED``."""
        if self._conns.get(conn.key) is conn:
            del self._conns[conn.key]
        conn.stopping = True
        if conn.idle is not None:
            conn.idle.cancel()
        for id in list(conn.users):
            session = self._sessions.get(id)
            if session is None or session.conn is not conn:
                continue
            self._detach(session)
            if notice is not None:
                session.model.notice(NoticeLevel.WARNING, notice)
        conn.users.clear()
        await conn.backend.close()

    def _detach(self, session: _Session, *, stay: bool = False) -> None:
        """``session`` loses its process; its Agent Session's token stops
        working. With ``stay`` it only leaves the agent's session."""
        if session.backend is not None:
            session.backend.detach()
        session.backend = None
        session.model.set_info(mcp_servers=())
        if stay:
            return
        if session.conn is not None:
            session.conn.users.discard(session.model.id)
        session.conn = None
        for ask in list(session.asks):
            ask.cancel()
        live = session.live
        if live is not None and not live.closed:
            self.core.agents.set_process(live, None)  # the new token is never handed out
        if session.task is not None:
            session.task.cancel()

    def _idle(self, conn: _Conn) -> None:
        """Start ``conn``'s idle timer if none of its sessions is busy."""
        if conn.idle is not None:
            conn.idle.cancel()
            conn.idle = None
        seconds = self.core.settings.get(core_settings.AGENT_IDLE_SECONDS)
        busy = any(t.model.state in _BUSY for id in conn.users if (t := self._sessions.get(id)) is not None)
        if seconds and not busy and not conn.stopping:
            conn.idle = asyncio.get_running_loop().call_later(
                seconds, lambda: self.core.spawn_detached(self._stop(conn, None), name="idle agent"))

    def live_changed(self, live: LiveSession) -> None:
        """Its grants did."""
        session = next((s for s in self._sessions.values() if s.live is live), None)
        if session is not None:
            session.model.set_info(live=live.live)

    def session_ended(self, live: LiveSession, reason: DetachReason) -> None:
        """``live`` ended: from now on nothing more goes to its agent. Its
        turn and process stop in ``ending``."""
        session = next((t for t in self._sessions.values() if t.live is live), None)
        if session is None or reason is DetachReason.EXIT:  # ``shutdown`` stopped everything
            return
        session.epoch += 1
        conn, task = session.conn, session.task
        self._detach(session)
        live.turn = None
        session.live = None
        session.model.set_info(live=None, state=SessionState.ENDED)
        self._give_up(session, session.queue)
        session.ending = self.core.spawn_detached(self._settle(session, conn, task), name=f"session {session.model.id} ended")

    async def _settle(self, session: _Session, conn: _Conn | None, task: asyncio.Task[None] | None) -> None:
        if task is not None:
            await asyncio.wait([task])
        if conn is not None:
            await self._release(conn)
        self._flush()
        self._advance(session)  # what was sent since, to a new Agent Session

    # --- turns --------------------------------------------------------------------------

    async def _run(self, session: _Session, backend: BackendSession, turn: TurnId, prompt: Prompt,
                   started: EventId | None) -> None:
        live = session.live
        owner = live.owner.name if live is not None else "core"
        stop = StopReason.DISCONNECTED
        try:
            with self.core.tracer.span("agent.session.turn", owner=owner, event=started) as span:
                meta = {CONTEXT_META: prompt.context} if prompt.context is not None else {}
                if (traceparent := getattr(self.core.tracer, "traceparent", lambda: None)()) is not None:
                    meta[TRACEPARENT_META] = traceparent
                try:
                    await self._turn_files(session, turn, start=True)
                    if session.backend is backend:
                        session.prompted.set()
                        stop = StopReason.CANCELLED if session.cancelled else await backend.prompt(prompt.parts, meta)
                except asyncio.CancelledError:
                    stop = StopReason.CANCELLED if session.backend is backend else StopReason.DISCONNECTED
                    raise
                except (OSError, EOFError):  # ConnectionError included
                    stop = StopReason.DISCONNECTED
                except Exception:  # a broken agent ends its turn, never the core
                    log.warning("session %s turn %s failed", session.model.id, turn, exc_info=True)
                    stop = StopReason.ERROR
                await self._turn_files(session, turn, start=False)
                if span.recording:
                    span.set("stop", Label(stop.value))
                    span.set("entries", sum(1 for e in session.model.entries.values() if e.turn == turn))
        finally:
            self._turn_ended(session, live, turn, stop)

    async def _turn_files(self, session: _Session, turn: TurnId, *, start: bool) -> None:
        """Take the checkpoint of ``turn``'s start or end. Without one the turn goes on."""
        model = session.model
        files = model.turns[turn].files
        if not start and files is None:
            return
        try:
            async with asyncio.timeout(CHECKPOINT_SECONDS):
                store = await self._files.store(model.directory)
                if store is None:
                    return
                if start:
                    session.root = store.root
                    for other in self._sessions.values():
                        if other is not session and other.root == store.root and other.model.directory.host == model.directory.host:
                            other.shared = session.shared = True
                with self.core.tracer.span("agent.session.checkpoint", owner="core"):
                    tree = await store.capture(model.id, f"{turn}-{'start' if start else 'end'}")
                    if files is None:
                        model.checkpoint(turn, FileCheckpoint(tree))
                        return
                    changed = tuple(await store.changes(files.start, tree)) if tree != files.start else ()
                    saved = {await store.host.realpath(p) for p in session.saved}
                    model.checkpoint(turn, FileCheckpoint(
                        files.start, tree, changed, tuple(p for p in changed if store.root / p in saved), session.shared))
            self.core.spawn_detached(self._files.trim(store), name="checkpoints trimmed")
        except (CheckpointFailed, TimeoutError, OSError, HostError) as e:
            log.warning("no checkpoint of session %s: %s", model.id, e or "it took too long")
            if not session.no_checkpoint_told:
                session.no_checkpoint_told = True
                model.notice(NoticeLevel.WARNING, "The files weren't checkpointed, so what this turn does to them can't "
                                                  f"be taken back here: {e if str(e) else 'it took too long'}")

    def _saved(self, record: EventRecord[BufferSaved]) -> None:
        for session in self._sessions.values():
            at = record.event.location
            if session.root is not None and at.host == session.model.directory.host and (
                    session.live is None or record.source != session.live.owner.name):
                session.saved.add(at.path)

    def _turn_ended(self, session: _Session, live: LiveSession | None, turn: TurnId, stop: StopReason) -> None:
        """``live`` is what it ran under, which may have ended, and another begun."""
        session.task = None
        session.prompted.set()  # whoever waits for it finds the turn over
        session.root = None
        for ask in list(session.asks):
            ask.cancel()
        session.model.end(stop)
        if live is not None:
            live.turn = None
            self.core.publish(TurnEnded(scope=GLOBAL_PATH, session=session.model.id, turn=turn, stop=stop),
                              source=live.owner.name)
        if session.live is live and session.model.state in _BUSY:
            self._state(session, SessionState.IDLE)
        if session.conn is not None:
            self._idle(session.conn)
        advance, session.advance = session.advance or stop is StopReason.END_TURN, False
        if advance:
            self._advance(session)
        self._flush()

    # --- the agent's own tools -------------------------------------------------------------

    async def _ask(self, session: _Session, call_id: str, args: Mapping[str, object], kelpye_tool: bool) -> PermissionOutcome:
        model = session.model
        found = next((e for e in reversed(model.entries.values())
                      if isinstance(e.body, ToolCall) and e.body.call_id == call_id), None)
        call = found.body if found is not None and isinstance(found.body, ToolCall) else None
        permission = permission_of(call.tool if call is not None else ToolKind.OTHER)
        asked = model.add(PermissionAsk(call_id, permission, call.title if call is not None else ""))
        live = session.live
        if kelpye_tool:
            outcome = PermissionOutcome.KELPYE_TOOL
        elif live is None or live.closed or session.task is None:
            outcome = PermissionOutcome.NOT_ASKED
        else:
            if found is not None and call is not None:
                model.replace(found.id, replace(call, status=ToolStatus.PAUSED))
            self._state(session, SessionState.NEEDS_YOU)
            task = asyncio.get_running_loop().create_task(self._decide(live, permission, args))
            session.asks.add(task)
            try:
                with self.core.tracer.span("agent.session.permission", owner=live.owner.name, event=None,
                                           **{"kelpye.agent.permission": permission}):
                    outcome = await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
                outcome = PermissionOutcome.CANCELLED
            finally:
                session.asks.discard(task)
                if session.task is not None and not session.asks:
                    self._state(session, SessionState.RUNNING)
            if found is not None and call is not None:
                now = model.entries[found.id].body
                if isinstance(now, ToolCall) and now.status is ToolStatus.PAUSED:
                    model.replace(found.id, replace(now, status=call.status))
        body = asked.body
        assert isinstance(body, PermissionAsk)
        model.replace(asked.id, replace(body, outcome=outcome))
        return outcome

    async def _decide(self, live: LiveSession, permission: str, args: Mapping[str, Any]) -> PermissionOutcome:
        perms = self.core.agent_permissions
        provider = perms.provider(permission)
        root = live.owner
        policy = perms.decide(permission).policy
        held = perms.holds(root, permission, provider)
        use = Use(_ACP[permission], provider, lambda: perms.provider(permission), args)
        try:
            await perms.check(root, use, client=self.core.clients.active(), unattended=False, wait=True)
        except PermissionDenied as e:
            if policy == "deny":
                return PermissionOutcome.POLICY_DENIED
            return PermissionOutcome.REFUSED if e.asked else PermissionOutcome.NOT_ASKED
        if policy == "allow":
            return PermissionOutcome.POLICY_ALLOWED
        if held:
            return PermissionOutcome.HELD
        return PermissionOutcome.ALLOWED_SESSION if perms.holds(root, permission, provider) else PermissionOutcome.ALLOWED_ONCE

    # --- watching and the record -----------------------------------------------------------

    def _changed(self, model: ConversationModel, entries: Sequence[Entry], turns: Sequence[Turn]) -> None:
        session = self._sessions.get(model.id)
        if session is None:
            return
        self._seq += 1
        session.seq = self._seq
        self._tell(SessionUpdate(self._seq, model.info(), tuple(entries), tuple(turns)))
        record = session.record
        record.entries.update((e.id, e) for e in entries)
        record.turns.update((t.id, t) for t in turns)
        if self._flush_at is None:
            with contextlib.suppress(RuntimeError):  # no running loop: written at the next flush
                self._flush_at = asyncio.get_running_loop().call_later(FLUSH_SECONDS, self._flush)

    def _tell(self, update: SessionUpdate) -> None:
        for watcher in self._watchers:
            watcher.put(update)

    def _store_of(self) -> SessionStore:
        if self._store is None:
            self._store = SessionStore(default_state_dir() / "sessions")
        return self._store

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        store = self._store_of()
        for stored in store.load():
            if stored.id in self._sessions:
                continue
            model = ConversationModel(stored.id, stored.server, stored.directory, stored.created, self._changed,
                                      title=stored.title)
            model.trusted = stored.trusted
            turns = [t if t.ended is not None else replace(t, ended=t.started, stop=StopReason.DISCONNECTED, fork=None)
                     for t in stored.turns.values()]
            model.restore(stored.entries.values(), turns, stored.tips, stored.place)
            model.updated = max([stored.created, *(e.at for e in stored.entries.values()),
                                 *(t.ended or t.started for t in turns)])
            session = self._sessions[model.id] = _Session(self, model)
            self._seq += 1
            session.seq = self._seq
            session.record = _Record(written=True, size=stored.size, title=stored.title, trusted=stored.trusted,
                                    place=model.place,
                                    turns={t.id: t for t in turns if t != stored.turns[t.id]})

    def _flush(self) -> None:
        if self._flush_at is not None:
            self._flush_at.cancel()
            self._flush_at = None
        keep = self.core.settings.get(core_settings.AGENT_KEEP_SESSIONS)
        for session in list(self._sessions.values()):
            record = session.record
            if not keep:
                record.entries.clear()
                record.turns.clear()
                continue
            model = session.model
            if record.full or (record.written and not record.entries and not record.turns
                               and record.title == model.title and record.trusted == model.trusted
                               and record.place == model.place):
                continue
            lines: list[dict[str, Any]] = []
            if not record.written:
                lines.append(header(model.id, model.server, model.directory, model.created))
                record.entries = dict(model.entries)
                record.turns = dict(model.turns)
            if record.title != model.title:
                lines.append({"type": "title", "title": model.title})
            if record.trusted != model.trusted:
                lines.append({"type": "trusted", "trusted": model.trusted})
            lines += [turn_record(t) for t in record.turns.values()]
            lines += [entry_record(e) for e in record.entries.values()]
            place = model.place
            if not record.written or record.place != place or record.turns:  # reading a new Turn moves the head there
                lines.append(head_record(place))
            try:
                size = self._store_of().append(model.id, lines, record.size)
            except OSError:
                log.warning("writing session %s failed", model.id, exc_info=True)
                continue
            if size is None:
                record.full = True
                model.notice(NoticeLevel.WARNING, "kelpye stopped keeping this session: its record is full.")
                continue
            record.size, record.written = size, True
            record.title, record.trusted, record.place = model.title, model.trusted, place
            record.entries.clear()
            record.turns.clear()
