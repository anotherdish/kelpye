"""``AgentThreads`` (runtime/agent_threads.py): the core's Threads, their
agent processes and their kept record.

- An agent process is an ``_Conn``, one per Agent Server and Host, shared
  by the open Threads using it and stopped when none does, or when every
  one of them has been idle for ``agent.idle_seconds``. Its exit only
  detaches its Threads: their Agent Sessions and grants stay, and the next
  prompt starts a process again, with a new launch token
  (``AgentManager.set_process``), and reopens the session without replay.
- A Thread's Agent Session ends with the Thread (``close``), with
  ``session-stop`` (seen as ``AgentDetached``), or at exit.
- Turns run in core tasks, so a Reload never interrupts one. Messages
  queued behind them wait here too: a Prompt was built for one Agent
  Session's Permissions, so none outlives it.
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

from kelpye.implementations.core.agent_permissions import Use
from kelpye.implementations.core.owners import actor
from kelpye.implementations.core.registrar import RegistrarImpl
from kelpye.implementations.threads.backend import (
    BackendConnection,
    BackendSession,
    ToolPatch,
)
from kelpye.implementations.threads.checkpoints import CheckpointFailed, Checkpoints
from kelpye.implementations.threads.files import FilesOf
from kelpye.implementations.threads.model import FilesUndo, Place, ThreadModel
from kelpye.implementations.threads.restoring import PathChange
from kelpye.implementations.threads.store import (
    ThreadStore,
    entry_record,
    head_record,
    header,
    turn_record,
)
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.hosts.host import Host, HostError
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye.interfaces.runtime.agent import AgentDetached, DetachReason, TurnEnded, TurnStarted
from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS, PermissionDenied
from kelpye.interfaces.runtime.agent_threads import (
    MAX_QUEUED,
    AgentThreads,
    BridgeServer,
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
    NoticeLevel,
    PermissionAsk,
    PermissionOutcome,
    PlanItem,
    Prompt,
    PromptId,
    Queued,
    QueueFull,
    RemotePage,
    Restored,
    StopReason,
    ThreadCommand,
    ThreadId,
    ThreadInfo,
    ThreadOption,
    ThreadState,
    ThreadUpdate,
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
from kelpye.interfaces.runtime.events import BufferSaved, EventId, EventRecord, WorkspaceTrustChanged
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.ui.client import default_state_dir

if TYPE_CHECKING:
    from kelpye.implementations.core.agents import AgentSession
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.threads")

FLUSH_SECONDS = 2.0
CHECKPOINT_SECONDS = 10.0
"""How long a turn waits for the checkpoint of its files."""
CONTEXT_META = "io.github.anotherdish.kelpye/llm-context"
"""The prompt's ``_meta`` key for the LLM Context id (reverse-DNS, per ACP's extensibility rules)."""
TRACEPARENT_META = "traceparent"
"""W3C Trace Context, sent while profiling so an agent's own traces can join kelpye's."""
_BUSY = frozenset({ThreadState.STARTING, ThreadState.RUNNING, ThreadState.NEEDS_YOU})
_ACP = {p.name: p for p in ACP_PERMISSIONS}
_DETACHED = {DetachReason.STOPPED: "Its Agent Session was stopped (session-stop)."}

type Launch = Callable[[Host, Sequence[str], Mapping[str, str], PurePosixPath, str], Awaitable[BackendConnection]]


async def _acp_launch(host: Host, argv: Sequence[str], env: Mapping[str, str], cwd: PurePosixPath,
                      server: str) -> BackendConnection:
    from kelpye.implementations.acp.launch import launch

    return await launch(host, argv, env, cwd, server=server)


class _Conn:
    """One agent process and the Threads using it."""

    def __init__(self, key: tuple[str, HostId], backend: BackendConnection, program: ResolvedProgram) -> None:
        self.key = key
        self.backend = backend
        self.program = program  # revoking the trust of a root holding its real path stops it
        self.users: set[ThreadId] = set()
        self.idle: asyncio.TimerHandle | None = None
        self.stopping = False


@dataclass
class _Record:
    """What of a Thread is in its file."""

    written: bool = False
    full: bool = False
    size: int = 0
    title: str | None = None
    place: Place = field(default_factory=Place)
    entries: dict[EntryId, Entry] = field(default_factory=dict)
    turns: dict[TurnId, Turn] = field(default_factory=dict)


@dataclass(frozen=True)
class _Waiting:
    id: PromptId
    prompt: Prompt
    cause: EventId | None


class _Thread:
    """One Thread's model and what runs it; the backend's sink for its session."""

    def __init__(self, manager: AgentThreadsImpl, model: ThreadModel) -> None:
        self.manager = manager
        self.model = model
        self.seq = 0
        self.session: AgentSession | None = None
        self.conn: _Conn | None = None
        self.backend: BackendSession | None = None
        self.task: asyncio.Task[None] | None = None
        self.asks: set[asyncio.Task[PermissionOutcome]] = set()
        self.lock = asyncio.Lock()
        self.record = _Record()
        self.no_bridge_told = False
        self.no_checkpoint_told = False
        self.queue: list[_Waiting] = []
        self.opening: list[tuple[str, bool]] | None = None  # cursors named while its session is opened
        self.root: PurePosixPath | None = None  # what its checkpoints hold
        self.saved: set[PurePosixPath] = set()  # by others, while its turn runs
        self.shared = False  # another Thread's turn ran in the same root meanwhile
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

    def info(self, *, title: str | None = None, options: Sequence[ThreadOption] | None = None,
             commands: Sequence[ThreadCommand] | None = None, usage: Usage | None = None) -> None:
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
    """A ``watch`` reader's pending updates, merged per Thread."""

    def __init__(self) -> None:
        self.pending: dict[ThreadId, ThreadUpdate] = {}
        self.wake = asyncio.Event()

    def put(self, update: ThreadUpdate) -> None:
        id = update.info.id
        old = self.pending.pop(id, None)
        if old is not None and not update.removed:
            entries = {e.id: e for e in old.entries} | {e.id: e for e in update.entries}
            turns = {t.id: t for t in old.turns} | {t.id: t for t in update.turns}
            update = replace(update, entries=tuple(entries.values()), turns=tuple(turns.values()))
        self.pending[id] = update
        self.wake.set()


class AgentThreadsImpl(AgentThreads):
    def __init__(self, core: Core) -> None:
        self.core = core
        self.launch: Launch = _acp_launch
        self._threads: dict[ThreadId, _Thread] = {}
        self._removed: dict[ThreadId, ThreadUpdate] = {}
        self._conns: dict[tuple[str, HostId], _Conn] = {}
        self._conn_locks: dict[tuple[str, HostId], asyncio.Lock] = {}
        self._watchers: set[_Watcher] = set()
        self._seq = 0
        self._store: ThreadStore | None = None
        self._loaded = False
        self._flush_at: asyncio.TimerHandle | None = None
        self._prompts = count(1)
        self._files = FilesOf(core, lambda: set(self._threads))
        registrar = RegistrarImpl(core, core.owner, GLOBAL)
        registrar.subscribe(AgentDetached, self._detached)
        registrar.subscribe(WorkspaceTrustChanged, self._trust_changed)
        registrar.subscribe(BufferSaved, self._saved)

    # --- reading ---------------------------------------------------------------------------

    def servers(self) -> Sequence[str]:
        return list(self.core.settings.get(core_settings.AGENT_SERVERS))

    def threads(self) -> Sequence[ThreadInfo]:
        self._load()
        return sorted((t.model.info() for t in self._threads.values()), key=lambda i: i.updated, reverse=True)

    def get(self, id: ThreadId) -> ThreadUpdate | None:
        self._load()
        t = self._threads.get(id)
        return t.model.snapshot(t.seq) if t is not None else None

    async def watch(self, since: int = 0) -> AsyncIterator[ThreadUpdate]:
        self._load()
        watcher = _Watcher()
        self._watchers.add(watcher)
        try:
            for t in sorted(self._threads.values(), key=lambda t: t.seq):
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

    async def start(self, server: str, *, cwd: Location) -> ThreadInfo:
        self._refuse_agent("start")
        if server not in self.core.settings.get(core_settings.AGENT_SERVERS):
            raise LaunchRefused(LaunchRefusal.UNKNOWN_SERVER, f"{server!r:.40} isn't in agent.servers")
        thread = self._add(ThreadModel(ThreadId("t" + secrets.token_hex(6)), server, cwd, time.time(), self._changed))
        with self.core.tracer.span("agent.thread.start", owner="core", event=None):
            await self._open(thread)
        return thread.model.info()

    async def resume(self, id: ThreadId) -> ThreadInfo:
        self._refuse_agent("resume")
        thread = self._thread(id)
        await self._open(thread)
        return thread.model.info()

    async def adopt(self, server: str, session: str, *, cwd: Location) -> ThreadInfo:
        self._refuse_agent("adopt")
        if server not in self.core.settings.get(core_settings.AGENT_SERVERS):
            raise LaunchRefused(LaunchRefusal.UNKNOWN_SERVER, f"{server!r:.40} isn't in agent.servers")
        model = ThreadModel(ThreadId("t" + secrets.token_hex(6)), server, cwd, time.time(), self._changed,
                            acp_session=session)
        thread = self._add(model)
        await self._open(thread, replay=True)
        return model.info()

    async def submit(self, id: ThreadId, prompt: Prompt, *, cause: EventId | None, now: bool = False) -> TurnId | None:
        self._refuse_agent("submit to")
        thread = self._thread(id)
        with self.core.tracer.span("agent.thread.submit", owner="core", event=cause):
            if not self._busy(thread):
                await self._open(thread)
                if not self._busy(thread):  # another message may have come first
                    return self._begin(thread, prompt, cause)
            if len(thread.queue) >= MAX_QUEUED:
                raise QueueFull(f"{MAX_QUEUED} messages already wait in thread {id}")
            waiting = _Waiting(PromptId(f"q{next(self._prompts)}"), prompt, cause)
            self._queue(thread, [*thread.queue, waiting])
            if now:
                await self.send_now(id, waiting.id)
        return None

    async def send_now(self, id: ThreadId, queued: PromptId | None = None) -> None:
        self._refuse_agent("submit to")
        thread = self._thread(id)
        w = next((w for w in thread.queue if queued is None or w.id == queued), None)
        if w is None:
            raise KeyError(f"thread {id} has no such message queued")
        rest = [x for x in thread.queue if x is not w]
        backend, session, task = thread.backend, thread.session, thread.task
        if task is not None and backend is not None and not w.prompt.command:
            self._queue(thread, rest)  # the turn may end meanwhile, and send the next
            await thread.prompted.wait()
            with self.core.tracer.span("agent.thread.steer", owner="core", event=w.cause):
                taken = await backend.steer(w.prompt.parts)
            if taken:
                thread.model.add(_message(w.prompt))
                return
            if thread.session is not session:  # it ended, and its queue with it
                self._give_up(thread, [w])
                return
            rest = thread.queue
        self._queue(thread, [w, *rest])
        if thread.task is None:
            await self._send_next(thread)
            return
        if thread.task is task:
            self.cancel(id)
        thread.advance = True

    def unqueue(self, id: ThreadId, queued: PromptId) -> Prompt | None:
        self._refuse_agent("change the queue of")
        thread = self._thread(id)
        w = next((w for w in thread.queue if w.id == queued), None)
        if w is None:
            return None
        self._queue(thread, [x for x in thread.queue if x is not w])
        return w.prompt

    def cancel(self, id: ThreadId) -> bool:
        self._refuse_agent("cancel")
        thread = self._thread(id)
        thread.advance = False
        if thread.task is None:
            return False
        thread.cancelled = True
        for ask in list(thread.asks):
            ask.cancel()
        if thread.backend is not None:
            self.core.spawn_detached(thread.backend.cancel(), name=f"thread {id} cancel")
        return True

    def can_go(self, id: ThreadId, turn: TurnId | None) -> bool:
        model = self._thread(id).model
        return (turn is None or turn in model.turns) and model.can_go(turn)

    def go(self, id: ThreadId, turn: TurnId | None) -> None:
        thread = self._thread(id)
        model = thread.model
        if turn is not None and turn not in model.turns:
            raise KeyError(f"thread {id} has no turn {turn!r:.40}")
        self._refuse_busy(thread)
        if turn == model.head:
            return
        if not model.can_go(turn):
            raise CantGoBack(f"{model.server} can't continue from there: it named no place to branch from")
        backend = thread.backend
        self._detach(thread, stay=True)
        model.set_info(head=turn, usage=None)
        if backend is not None:
            self.core.spawn_detached(backend.close(), name=f"thread {id} branch left")

    def _refuse_busy(self, thread: _Thread) -> None:
        if self._busy(thread) or thread.lock.locked():
            raise CantGoBack("its turn is still running: cancel it first" if self._busy(thread) else
                             "its files are being restored")

    async def plan_files(self, id: ThreadId, turn: TurnId | None, *, undo: bool = False) -> FilePlan:
        thread = self._thread(id)
        self._refuse_busy(thread)
        with self.core.tracer.span("agent.thread.files.plan", owner="core"):
            store, _, changes = await self._work_out(thread, turn, undo)
        return self._files.plan(thread.model, turn, undo, store.root, changes)

    async def restore_files(self, plan: FilePlan) -> Restored:
        thread = self._thread(plan.thread)
        self._refuse_busy(thread)
        model = thread.model
        async with thread.lock:  # a message sent meanwhile waits for the files
            with self.core.tracer.span("agent.thread.files.restore", owner="core") as span:
                store, before, changes = await self._work_out(thread, plan.to, plan.undo)
                done = await self._files.restore(store, model, changes)
                span.set("files", len(changes))
                span.set("failed", len(done.failed))
                to = model.undo.files_at if plan.undo and model.undo is not None else plan.to
                try:
                    undo = FilesUndo(before, await store.capture(model.id, "restored"), model.files_at)
                except CheckpointFailed as e:
                    log.warning("the restore of thread %s can't be undone: %s", model.id, e)
                    undo = None
                model.moved_files(model.files_at if done.failed else to, undo)
                if done.changes:
                    model.notice(NoticeLevel.WARNING if done.failed else NoticeLevel.INFO, _restored(done))
        return done

    async def _work_out(self, thread: _Thread, turn: TurnId | None,
                        undo: bool) -> tuple[Checkpoints, TreeId, list[PathChange]]:
        """Capture the files, and work out what becomes of them."""
        model = thread.model
        if turn is not None and turn not in model.turns:
            raise KeyError(f"thread {model.id} has no turn {turn!r:.40}")
        try:
            store = await self._files.store(model.cwd)
            if store is None:
                raise CantGoBack(f"there are no checkpoints of the files in {model.cwd.path}")
            steps = await self._files.steps(store, model, turn, undo)
            now = await store.capture(model.id, "before")
            return store, now, await self._files.changes(store, steps, now)
        except CheckpointFailed as e:
            raise CantGoBack(str(e)) from None

    async def diff(self, id: ThreadId, turn: TurnId) -> str:
        model = self._thread(id).model
        if turn not in model.turns:
            raise KeyError(f"thread {id} has no turn {turn!r:.40}")
        files = model.turns[turn].files
        try:
            store = await self._files.store(model.cwd)
            if store is None or files is None or files.end is None:
                raise CantGoBack("no checkpoint was taken of that turn")
            return await store.patch(files.start, files.end)
        except CheckpointFailed as e:
            raise CantGoBack(str(e)) from None

    async def close(self, id: ThreadId) -> None:
        self._refuse_agent("close")
        thread = self._thread(id)
        session = thread.session
        await self._end(thread, None)
        if session is not None and not session.closed:
            self.core.agents.close(session, DetachReason.THREAD_CLOSED)

    async def delete(self, id: ThreadId) -> None:
        self._refuse_agent("delete")
        thread = self._thread(id)
        await self.close(id)
        model = thread.model
        if model.tips:
            try:
                host = await self.core.hosts.get(model.cwd.host)
                conn = await self._acquire(model.server, host, model.cwd)
                try:
                    for acp_session in list(model.tips):
                        try:
                            await conn.backend.delete(acp_session)
                        except Exception as e:  # the agent's refusal of one keeps none of the others
                            log.warning("deleting the agent's session %s of thread %s failed: %s", acp_session, id, e)
                finally:
                    await self._release(conn)
            except (LaunchRefused, OSError, RuntimeError) as e:
                log.warning("deleting the agent's sessions of thread %s failed: %s", id, e)
        del self._threads[id]
        self._store_of().remove(id)
        if any(t.files is not None for t in model.turns.values()):
            self.core.spawn_detached(self._files.drop(model), name=f"thread {id} checkpoints dropped")
        self._seq += 1
        gone = ThreadUpdate(self._seq, replace(model.info(), state=ThreadState.ENDED), removed=True)
        self._removed[id] = gone
        self._tell(gone)

    async def set_option(self, id: ThreadId, option: str, value: str | bool) -> None:
        self._refuse_agent("set options of")
        thread = self._thread(id)
        if option not in {o.id for o in thread.model.options}:
            raise KeyError(f"thread {id} has no option {option!r:.40}")
        if thread.backend is None and thread.session is not None:  # it went to another branch
            await self._open(thread)
        if thread.backend is None:
            raise RuntimeError(f"thread {id} isn't open")
        await thread.backend.set_option(option, value)

    async def remote(self, server: str, *, cwd: Location, cursor: str | None = None) -> RemotePage:
        self._refuse_agent("list sessions of")
        host = await self.core.hosts.get(cwd.host)
        conn = await self._acquire(server, host, cwd)
        try:
            return await conn.backend.list(cwd.path, cursor)
        finally:
            await self._release(conn)

    # --- the core's side -------------------------------------------------------------------

    async def shutdown(self) -> None:
        """The core is closing: end every turn, write every record, stop every agent."""
        for thread in list(self._threads.values()):
            if thread.task is not None:
                thread.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await thread.task
            self._give_up(thread, thread.queue)
        for conn in list(self._conns.values()):
            await self._stop(conn, None)
        if self._flush_at is not None:
            self._flush_at.cancel()
        self._flush()

    def _refuse_agent(self, what: str) -> None:
        who = actor()
        if who is not None and who.agent_session:
            raise PermissionError(f"{who.label or who.name} is an Agent Session and can't {what} Threads")

    def _thread(self, id: ThreadId) -> _Thread:
        self._load()
        thread = self._threads.get(id)
        if thread is None:
            raise KeyError(f"no thread {id!r:.40}")
        return thread

    def _add(self, model: ThreadModel) -> _Thread:
        self._load()
        thread = self._threads[model.id] = _Thread(self, model)
        self._changed(model, (), ())
        return thread

    def _state(self, thread: _Thread, state: ThreadState) -> None:
        thread.model.set_info(state=state)
        conn = thread.conn
        if state in _BUSY and conn is not None and conn.idle is not None:
            conn.idle.cancel()
            conn.idle = None
        if thread.session is not None and not thread.session.closed:
            self.core.agents.set_state(thread.session, state)

    # --- the queue -----------------------------------------------------------------------------

    def _busy(self, thread: _Thread) -> bool:
        return thread.task is not None or thread.model.state in _BUSY

    def _queue(self, thread: _Thread, queue: Sequence[_Waiting]) -> None:
        thread.queue = list(queue)
        thread.model.set_info(queue=tuple(Queued(w.id, w.prompt.text) for w in queue))

    def _give_up(self, thread: _Thread, waiting: Sequence[_Waiting]) -> None:
        """Say that ``waiting`` won't be sent: nothing the user wrote just disappears."""
        waiting = list(waiting)
        self._queue(thread, [w for w in thread.queue if w not in waiting])
        for w in waiting:
            thread.model.notice(NoticeLevel.WARNING, f"Not sent, as the session ended: {w.prompt.text}")

    def _advance(self, thread: _Thread) -> None:
        if thread.queue and not self._busy(thread):
            self.core.spawn_detached(self._send_next(thread), name=f"thread {thread.model.id} next message")

    async def _send_next(self, thread: _Thread) -> None:
        """Send the next message queued, unless a turn runs first."""
        try:
            await self._open(thread)
        except LaunchRefused:
            return  # its Notice says why
        if thread.queue and not self._busy(thread):
            w = thread.queue[0]
            self._queue(thread, thread.queue[1:])
            self._begin(thread, w.prompt, w.cause)

    def _begin(self, thread: _Thread, prompt: Prompt, cause: EventId | None) -> TurnId:
        """Start a turn of an open, idle Thread."""
        model, session, backend = thread.model, thread.session, thread.backend
        assert session is not None and backend is not None
        turn = Turn(TurnId(f"u{len(model.turns) + 1}"), time.time(), context=prompt.context, cause=cause,
                    parent=model.head, acp_session=backend.acp_session, files_from=model.files_at)
        thread.saved.clear()
        thread.prompted.clear()
        thread.cancelled = thread.shared = False
        model.begin(turn)
        model.add(_message(prompt))
        session.turn = turn.id
        self._state(thread, ThreadState.RUNNING)
        started = self.core.publish(
            TurnStarted(scope=GLOBAL_PATH, session=session.owner.name, thread=model.id, turn=turn.id,
                        context=prompt.context), source=session.owner.name, cause=cause)
        thread.task = self.core.spawn_detached(self._run(thread, backend, turn.id, prompt, started),
                                               name=f"thread {model.id} turn {turn.id}")
        return turn.id

    # --- opening and processes ---------------------------------------------------------------

    async def _open(self, thread: _Thread, *, replay: bool = False) -> None:
        """Give ``thread`` an Agent Session, an agent process and its ACP session."""
        async with thread.lock:
            if thread.backend is not None:
                return
            model = thread.model
            agents = self.core.agents
            conn: _Conn | None = None
            held, options, queued = thread.conn, model.options, bool(thread.queue)
            thread.opening = []
            self._state(thread, ThreadState.STARTING)
            try:
                host = await self.core.hosts.get(model.cwd.host)
                if thread.session is None or thread.session.closed:
                    session = agents.launch_session(model.server, model.id, actor=actor()).session
                    thread.session = session
                    model.set_info(session=session.owner.name, label=session.label)
                    agents.set_state(session, ThreadState.STARTING)
                session = thread.session
                conn = await self._acquire(model.server, host, model.cwd)
                token = agents.set_process(session, conn.backend.pid if host.id == LOCAL else None)
                mcp = self._bridge(thread, host, token)
                backend: BackendSession
                ended_here, fork = model.session_at(model.head), model.fork_at(model.head)
                if replay and not conn.backend.can_load:
                    raise RuntimeError(f"{model.server} can't load its sessions")
                if ended_here is not None and (replay or conn.backend.can_resume or conn.backend.can_load):
                    backend = await conn.backend.reopen(ended_here, model.cwd.path, mcp, thread, replay=replay)
                elif fork is not None:
                    backend = await conn.backend.fork(fork, model.cwd.path, mcp, thread)
                elif model.head is None and not model.replayed:
                    backend = await conn.backend.new(model.cwd.path, mcp, thread)
                else:
                    model.notice(NoticeLevel.WARNING, f"{model.server} can't reopen its earlier session, so this "
                                                      "Thread continues in a new one without that context.")
                    backend = await conn.backend.new(model.cwd.path, mcp, thread)
            except (LaunchRefused, RuntimeError, OSError) as e:
                if conn is not None:
                    conn.users.discard(model.id)
                    await self._release(conn)
                thread.conn = None
                refusal = e if isinstance(e, LaunchRefused) else LaunchRefused(LaunchRefusal.PROTOCOL, str(e))
                model.notice(NoticeLevel.ERROR, f"{model.server} couldn't be started: {refusal}")
                session, thread.session = thread.session, None
                model.set_info(session=None, label=None)
                if session is not None and not session.closed:
                    agents.close(session, DetachReason.THREAD_CLOSED)
                self._state(thread, ThreadState.FAILED)
                self._give_up(thread, thread.queue)
                raise refusal from None
            finally:
                cursors, thread.opening = thread.opening or [], None
            thread.backend, thread.conn = backend, conn
            conn.users.add(model.id)
            model.opened(backend.acp_session)
            for cursor, can_fork in cursors:
                model.cursor(ForkPoint(backend.acp_session, cursor), can_fork)
            model.set_info(capabilities=conn.backend.capabilities)
            if held is conn:  # the same agent, another branch: its options are the Thread's
                await self._keep_options(thread, backend, options)
            self._state(thread, ThreadState.IDLE)
            self._idle(conn)
            self.core.spawn_detached(self._files.warm(model.cwd), name=f"thread {model.id} files taken in")
            if not queued:
                self._advance(thread)  # what was queued meanwhile, unless the caller sends something first

    async def _keep_options(self, thread: _Thread, backend: BackendSession, wanted: Sequence[ThreadOption]) -> None:
        now = {o.id: o.value for o in thread.model.options}
        for o in wanted:
            if o.id in now and now[o.id] != o.value:
                try:
                    await backend.set_option(o.id, o.value)
                except Exception as e:  # the agent's refusal, in whatever form
                    thread.model.notice(NoticeLevel.WARNING, f"{o.name} is no longer {o.value}: {e}")

    def _bridge(self, thread: _Thread, host: Host, token: bytes) -> list[BridgeServer]:
        socket = self.core.socket
        if host.id == LOCAL and socket is not None:
            return [bridge_server(socket, token)]
        if not thread.no_bridge_told:
            thread.no_bridge_told = True
            why = (f"it runs on the Host {host.id}" if host.id != LOCAL else "this kelpye isn't serving its socket")
            thread.model.notice(NoticeLevel.WARNING, f"kelpye's tools aren't available to this agent: {why}.")
        return []

    async def _acquire(self, server: str, host: Host, cwd: Location) -> _Conn:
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
            program, entry = await self.core.agents.resolve_server(server, host, workspace)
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
        """A use of ``conn`` ended: stop it unless an open Thread uses it."""
        if not conn.users:
            await self._stop(conn, None)

    async def _stop(self, conn: _Conn, notice: str | None) -> None:
        """Stop ``conn``'s process. Its Threads stay open; their turns end ``DISCONNECTED``."""
        if self._conns.get(conn.key) is conn:
            del self._conns[conn.key]
        conn.stopping = True
        if conn.idle is not None:
            conn.idle.cancel()
        for id in list(conn.users):
            thread = self._threads.get(id)
            if thread is None or thread.conn is not conn:
                continue
            self._detach(thread)
            if notice is not None:
                thread.model.notice(NoticeLevel.WARNING, notice)
        conn.users.clear()
        await conn.backend.close()

    def _detach(self, thread: _Thread, *, stay: bool = False) -> None:
        """``thread`` loses its process; its Agent Session's token stops
        working. With ``stay`` it only leaves the agent's session."""
        if thread.backend is not None:
            thread.backend.detach()
        thread.backend = None
        if stay:
            return
        if thread.conn is not None:
            thread.conn.users.discard(thread.model.id)
        thread.conn = None
        for ask in list(thread.asks):
            ask.cancel()
        session = thread.session
        if session is not None and not session.closed:
            self.core.agents.set_process(session, None)  # the new token is never handed out
        if thread.task is not None:
            thread.task.cancel()

    def _idle(self, conn: _Conn) -> None:
        """Start ``conn``'s idle timer if none of its Threads is busy."""
        if conn.idle is not None:
            conn.idle.cancel()
            conn.idle = None
        seconds = self.core.settings.get(core_settings.AGENT_IDLE_SECONDS)
        busy = any(t.model.state in _BUSY for id in conn.users if (t := self._threads.get(id)) is not None)
        if seconds and not busy and not conn.stopping:
            conn.idle = asyncio.get_running_loop().call_later(
                seconds, lambda: self.core.spawn_detached(self._stop(conn, None), name="idle agent"))

    async def _end(self, thread: _Thread, notice: str | None) -> None:
        """``thread`` is no longer open: its turn ends, its process may stop."""
        if notice is not None:
            thread.model.notice(NoticeLevel.INFO, notice)
        conn = thread.conn
        task = thread.task
        self._detach(thread)
        if task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if thread.session is not None:
            self.core.agents.set_state(thread.session, None)
            thread.session.turn = None
        thread.session = None
        thread.model.set_info(session=None, label=None, state=ThreadState.ENDED)
        self._give_up(thread, thread.queue)
        if conn is not None:
            await self._release(conn)
        self._flush()

    def _detached(self, record: EventRecord[AgentDetached]) -> None:
        event = record.event
        thread = next((t for t in self._threads.values()
                       if t.session is not None and t.session.owner.name == event.session), None)
        if thread is not None:
            self.core.spawn_detached(self._end(thread, _DETACHED.get(event.reason)), name=f"thread {thread.model.id} ended")

    # --- turns --------------------------------------------------------------------------

    async def _run(self, thread: _Thread, backend: BackendSession, turn: TurnId, prompt: Prompt,
                   started: EventId | None) -> None:
        session = thread.session
        owner = session.owner.name if session is not None else "core"
        stop = StopReason.DISCONNECTED
        try:
            with self.core.tracer.span("agent.thread.turn", owner=owner, event=started) as span:
                meta = {CONTEXT_META: prompt.context} if prompt.context is not None else {}
                if (traceparent := getattr(self.core.tracer, "traceparent", lambda: None)()) is not None:
                    meta[TRACEPARENT_META] = traceparent
                try:
                    await self._turn_files(thread, turn, start=True)
                    if thread.backend is backend:
                        thread.prompted.set()
                        stop = StopReason.CANCELLED if thread.cancelled else await backend.prompt(prompt.parts, meta)
                except asyncio.CancelledError:
                    stop = StopReason.CANCELLED if thread.backend is backend else StopReason.DISCONNECTED
                    raise
                except (OSError, EOFError):  # ConnectionError included
                    stop = StopReason.DISCONNECTED
                except Exception:  # a broken agent ends its turn, never the core
                    log.warning("thread %s turn %s failed", thread.model.id, turn, exc_info=True)
                    stop = StopReason.ERROR
                await self._turn_files(thread, turn, start=False)
                if span.recording:
                    span.set("stop", Label(stop.value))
                    span.set("entries", sum(1 for e in thread.model.entries.values() if e.turn == turn))
        finally:
            self._turn_ended(thread, turn, stop)

    async def _turn_files(self, thread: _Thread, turn: TurnId, *, start: bool) -> None:
        """Take the checkpoint of ``turn``'s start or end. Without one the turn goes on."""
        model = thread.model
        files = model.turns[turn].files
        if not start and files is None:
            return
        try:
            async with asyncio.timeout(CHECKPOINT_SECONDS):
                store = await self._files.store(model.cwd)
                if store is None:
                    return
                if start:
                    thread.root = store.root
                    for other in self._threads.values():
                        if other is not thread and other.root == store.root and other.model.cwd.host == model.cwd.host:
                            other.shared = thread.shared = True
                with self.core.tracer.span("agent.thread.checkpoint", owner="core"):
                    tree = await store.capture(model.id, f"{turn}-{'start' if start else 'end'}")
                    if files is None:
                        model.checkpoint(turn, FileCheckpoint(tree))
                        return
                    changed = tuple(await store.changes(files.start, tree)) if tree != files.start else ()
                    saved = {await store.host.realpath(p) for p in thread.saved}
                    model.checkpoint(turn, FileCheckpoint(
                        files.start, tree, changed, tuple(p for p in changed if store.root / p in saved), thread.shared))
            self.core.spawn_detached(self._files.trim(store), name="checkpoints trimmed")
        except (CheckpointFailed, TimeoutError, OSError, HostError) as e:
            log.warning("no checkpoint of thread %s: %s", model.id, e or "it took too long")
            if not thread.no_checkpoint_told:
                thread.no_checkpoint_told = True
                model.notice(NoticeLevel.WARNING, "The files weren't checkpointed, so what this turn does to them can't "
                                                  f"be taken back here: {e if str(e) else 'it took too long'}")

    def _saved(self, record: EventRecord[BufferSaved]) -> None:
        for thread in self._threads.values():
            at = record.event.location
            if thread.root is not None and at.host == thread.model.cwd.host and (
                    thread.session is None or record.source != thread.session.owner.name):
                thread.saved.add(at.path)

    def _turn_ended(self, thread: _Thread, turn: TurnId, stop: StopReason) -> None:
        thread.task = None
        thread.prompted.set()  # whoever waits for it finds the turn over
        thread.root = None
        for ask in list(thread.asks):
            ask.cancel()
        thread.model.end(stop)
        session = thread.session
        if session is not None:
            session.turn = None
            if not session.closed:
                self.core.publish(TurnEnded(scope=GLOBAL_PATH, session=session.owner.name, thread=thread.model.id,
                                            turn=turn, stop=stop), source=session.owner.name)
        if thread.model.state in _BUSY:
            self._state(thread, ThreadState.IDLE if thread.session is not None else ThreadState.ENDED)
        if thread.conn is not None:
            self._idle(thread.conn)
        advance, thread.advance = thread.advance or stop is StopReason.END_TURN, False
        if advance:
            self._advance(thread)
        self._flush()

    # --- the agent's own tools -------------------------------------------------------------

    async def _ask(self, thread: _Thread, call_id: str, args: Mapping[str, object], kelpye_tool: bool) -> PermissionOutcome:
        model = thread.model
        found = next((e for e in reversed(model.entries.values())
                      if isinstance(e.body, ToolCall) and e.body.call_id == call_id), None)
        call = found.body if found is not None and isinstance(found.body, ToolCall) else None
        permission = permission_of(call.tool if call is not None else ToolKind.OTHER)
        asked = model.add(PermissionAsk(call_id, permission, call.title if call is not None else ""))
        session = thread.session
        if kelpye_tool:
            outcome = PermissionOutcome.KELPYE_TOOL
        elif session is None or session.closed or thread.task is None:
            outcome = PermissionOutcome.NOT_ASKED
        else:
            if found is not None and call is not None:
                model.replace(found.id, replace(call, status=ToolStatus.PAUSED))
            self._state(thread, ThreadState.NEEDS_YOU)
            task = asyncio.get_running_loop().create_task(self._decide(session, permission, args))
            thread.asks.add(task)
            try:
                with self.core.tracer.span("agent.thread.permission", owner=session.owner.name, event=None,
                                           **{"kelpye.agent.permission": permission}):
                    outcome = await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
                outcome = PermissionOutcome.CANCELLED
            finally:
                thread.asks.discard(task)
                if thread.task is not None and not thread.asks:
                    self._state(thread, ThreadState.RUNNING)
            if found is not None and call is not None:
                now = model.entries[found.id].body
                if isinstance(now, ToolCall) and now.status is ToolStatus.PAUSED:
                    model.replace(found.id, replace(now, status=call.status))
        body = asked.body
        assert isinstance(body, PermissionAsk)
        model.replace(asked.id, replace(body, outcome=outcome))
        return outcome

    async def _decide(self, session: AgentSession, permission: str, args: Mapping[str, Any]) -> PermissionOutcome:
        perms = self.core.agent_permissions
        provider = perms.provider(permission)
        root = session.owner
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

    def _changed(self, model: ThreadModel, entries: Sequence[Entry], turns: Sequence[Turn]) -> None:
        thread = self._threads.get(model.id)
        if thread is None:
            return
        self._seq += 1
        thread.seq = self._seq
        self._tell(ThreadUpdate(self._seq, model.info(), tuple(entries), tuple(turns)))
        record = thread.record
        record.entries.update((e.id, e) for e in entries)
        record.turns.update((t.id, t) for t in turns)
        if self._flush_at is None:
            with contextlib.suppress(RuntimeError):  # no running loop: written at the next flush
                self._flush_at = asyncio.get_running_loop().call_later(FLUSH_SECONDS, self._flush)

    def _tell(self, update: ThreadUpdate) -> None:
        for watcher in self._watchers:
            watcher.put(update)

    def _store_of(self) -> ThreadStore:
        if self._store is None:
            self._store = ThreadStore(default_state_dir() / "threads")
        return self._store

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        store = self._store_of()
        for stored in store.load():
            if stored.id in self._threads:
                continue
            model = ThreadModel(stored.id, stored.server, stored.cwd, stored.created, self._changed, title=stored.title)
            turns = [t if t.ended is not None else replace(t, ended=t.started, stop=StopReason.DISCONNECTED, fork=None)
                     for t in stored.turns.values()]
            model.restore(stored.entries.values(), turns, stored.tips, stored.place)
            model.updated = max([stored.created, *(e.at for e in stored.entries.values()),
                                 *(t.ended or t.started for t in turns)])
            thread = self._threads[model.id] = _Thread(self, model)
            self._seq += 1
            thread.seq = self._seq
            thread.record = _Record(written=True, size=stored.size, title=stored.title,
                                    place=model.place,
                                    turns={t.id: t for t in turns if t != stored.turns[t.id]})

    def _flush(self) -> None:
        if self._flush_at is not None:
            self._flush_at.cancel()
            self._flush_at = None
        keep = self.core.settings.get(core_settings.AGENT_KEEP_THREADS)
        for thread in list(self._threads.values()):
            record = thread.record
            if not keep:
                record.entries.clear()
                record.turns.clear()
                continue
            model = thread.model
            if record.full or (record.written and not record.entries and not record.turns
                               and record.title == model.title and record.place == model.place):
                continue
            lines: list[dict[str, Any]] = []
            if not record.written:
                lines.append(header(model.id, model.server, model.cwd, model.created))
                record.entries = dict(model.entries)
                record.turns = dict(model.turns)
            if record.title != model.title:
                lines.append({"type": "title", "title": model.title})
            lines += [turn_record(t) for t in record.turns.values()]
            lines += [entry_record(e) for e in record.entries.values()]
            place = model.place
            if not record.written or record.place != place or record.turns:  # reading a new Turn moves the head there
                lines.append(head_record(place))
            try:
                size = self._store_of().append(model.id, lines, record.size)
            except OSError:
                log.warning("writing thread %s failed", model.id, exc_info=True)
                continue
            if size is None:
                record.full = True
                model.notice(NoticeLevel.WARNING, "kelpye stopped keeping this Thread: its record is full.")
                continue
            record.size, record.written = size, True
            record.title, record.place = model.title, place
            record.entries.clear()
            record.turns.clear()
