"""Agent Sessions (runtime/agent.py, ui/agent.py, runtime/agent_threads.py):
attach, launch and bind, each session's channels, tool dispatch, Event
Feed and Agent Log, the indicator every Client shows while a session is
attached, and the core's Agent Permission asks.

A session is the core's sub-owner ``core:agent-<n>``, so it survives a
Reload, and everything it creates closes with it. A session holds the
owner, grants, Feed and log; a ``SessionChannel`` is one connection to it.
A session attached by asking has one channel and ends with it; a launched
session outlives its channels and ends only through ``AgentManager.close``,
``session-stop`` or exit. A tool call runs in its
own task, in a fresh context, acting as the session: the Plugin that
registered the tool can unload meanwhile without cancelling it, and the
call's Events and Command runs carry the session as ``source`` and its
``AgentToolCalled`` as Cause. Before it runs, its Permission is checked
(``agent_permissions.AgentPermissionsImpl.check``); an ask waits inside the call.
"""

from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import logging
import math
import secrets
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.agent_permissions import Answer, Use, shown_args, tool_consequence
from kelpye.implementations.core.owners import Owner, acting, run_as
from kelpye.implementations.core.registrar import PluginApiImpl, RegistrarImpl
from kelpye.interfaces import core_settings
from kelpye.interfaces.commands import config_reload
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, Provenance
from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.programs import ResolvedProgram, resolve_program
from kelpye.interfaces.hosts.workspace import TrustChoice, Workspace
from kelpye.interfaces.runtime import agent as runtime_agent
from kelpye.interfaces.runtime.agent import (
    LOG_ENTRY_BYTES,
    AgentAttached,
    AgentDetached,
    AgentSessionInfo,
    AgentTool,
    AgentToolCalled,
    DetachReason,
    FeedPage,
    ToolContext,
)
from kelpye.interfaces.runtime.agent_permissions import ATTACH, PermissionDenied, PermissionInfo, PermissionKind
from kelpye.interfaces.runtime.agent_threads import (
    AgentServer,
    LaunchRefusal,
    LaunchRefused,
    ThreadId,
    ThreadState,
    TurnId,
)
from kelpye.interfaces.runtime.events import (
    BufferClosed,
    CommandInvoked,
    Event,
    EventId,
    EventRecord,
    KeyInput,
    KeyPending,
    ViewClosed,
)
from kelpye.interfaces.ui import agent as ui_agent
from kelpye.interfaces.ui import prompt as ui_prompt
from kelpye.interfaces.ui.agent import (
    AgentHello,
    AgentRefused,
    AgentUpdate,
    ImageContent,
    JsonObject,
    Peer,
    TextContent,
    ToolResult,
    ToolsChanged,
    ToolSpec,
)
from kelpye.interfaces.ui.client import ClientId, Exit
from kelpye.interfaces.ui.prompt import Candidate, PromptCancelled
from kelpye.interfaces.ui.view import AtCenter, AtCorner, Corner, ViewId

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.agents")

APPROVAL_DELAY = 1.0
"""Seconds after the attach prompt appears or changes during which accepting it does nothing."""
MAX_FACT_CHARS = 200
"""Each fact the attach prompt shows about the agent, cut to this."""
MAX_ERROR_CHARS = 500
MAX_SHOWN_FILES = 20
"""Changed config files the ``config-reload`` ask names; the rest are counted."""
SESSION = "for this session"

_allowed: ContextVar[list[str] | None] = ContextVar("kelpye.agent_allowed", default=None)
"""The allowed Permission checks of the tool call running now, for its Agent Log entry."""


def error(message: str) -> ToolResult:
    """An error result: one line, never a traceback."""
    line = message.splitlines()[0] if message.strip() else "failed"
    return ToolResult.text(line.strip()[:MAX_ERROR_CHARS], error=True)


# --- the Event Feed ---------------------------------------------------------------------


class EventFeedImpl:
    """Implements ``EventFeed`` for one session: the records published since
    it attached, minus the redacted ones (runtime/agent.py, Redaction).

    Ids of records that left the Feed are kept, as many as it holds, to
    count ``dropped``; a ``since`` older than those counts every record
    that left.
    """

    def __init__(self, core: Core, session: str) -> None:
        self._core = core
        self._session = session
        self._records: deque[EventRecord[Event]] = deque()
        self._gone: deque[EventId] = deque()  # ids that left, oldest first
        self._gone_total = 0
        self._waiters: set[asyncio.Future[None]] = set()

    def add(self, record: EventRecord[Event]) -> None:
        event = record.event
        if isinstance(event, (KeyInput, KeyPending)):
            return
        if isinstance(event, AgentToolCalled) and event.session == self._session:
            return
        if isinstance(event, CommandInvoked) and event.keys:
            record = EventRecord(record.id, replace(event, keys=()), record.cause, record.source)
        self._records.append(record)
        size = self._core.settings.get(core_settings.AGENT_FEED_SIZE)
        while len(self._records) > size:
            self._gone.append(self._records.popleft().id)
            self._gone_total += 1
        while len(self._gone) > size:
            self._gone.popleft()
        self._wake()

    def _wake(self) -> None:
        for w in self._waiters:
            if not w.done():
                w.set_result(None)
        self._waiters.clear()

    def close(self) -> None:
        self._wake()

    def _after(self, since: EventId | None) -> bool:
        return bool(self._records) and (since is None or self._records[-1].id > since)

    def read(self, since: EventId | None = None) -> FeedPage:
        if since is None:
            records = tuple(self._records)
            dropped = self._gone_total
        else:
            records = tuple(r for r in self._records if r.id > since)
            if self._gone and since < self._gone[0]:
                dropped = self._gone_total
            else:
                dropped = sum(1 for i in self._gone if i > since)
        if records:
            cursor = records[-1].id
        elif since is not None:
            cursor = since
        else:
            cursor = self._gone[-1] if self._gone else EventId(0)
        return FeedPage(records, dropped, cursor)

    async def wait(self, since: EventId | None, timeout: float) -> FeedPage:
        if not isinstance(timeout, (int, float)) or math.isnan(timeout) or timeout < 0:
            raise ValueError("timeout must be a number of seconds, at least 0")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(timeout, runtime_agent.MAX_WAIT_SECONDS)
        while not self._after(since):
            left = deadline - loop.time()
            if left <= 0:
                break
            waiter: asyncio.Future[None] = loop.create_future()
            self._waiters.add(waiter)
            try:
                await asyncio.wait_for(waiter, left)
            except TimeoutError:
                break
            finally:
                self._waiters.discard(waiter)
        return self.read(since)


# --- the Agent Log -------------------------------------------------------------------------


def _cut(text: str, limit: int = LOG_ENTRY_BYTES) -> str:
    data = text.encode("utf-8", "surrogatepass")
    if len(data) <= limit:
        return text
    return data[: limit - 3].decode("utf-8", "ignore") + "..."


def _describe(result: ToolResult) -> str:
    parts = [c.text if isinstance(c, TextContent) else f"[image {c.media_type} {len(c.data)}]" for c in result.content]
    return ("error: " if result.is_error else "") + _cut("\n".join(parts))


class AgentLog:
    """One session's ``*<label>*`` Buffer: unlisted, read-only, owned by the
    core, and closable only by the user. Made again if the user closed it
    while the session still calls tools. ``shown`` once ``session-log-show``
    showed it; a log never shown is closed when its session ends."""

    def __init__(self, core: Core, label: str) -> None:
        self._core = core
        self.label = label
        self.shown = False
        self._buffer: BufferImpl | None = None

    @property
    def buffer(self) -> BufferImpl | None:
        b = self._buffer
        return b if b is not None and not b.closed else None

    def open(self) -> BufferImpl:
        b = self.buffer
        if b is None:
            with run_as(self._core.owner):
                b = self._core.buffers.create(f"*{self.label}*", listed=False, read_only=True)
            b.user_closes = True
            self._buffer = b
        return b

    def show(self) -> BufferImpl:
        """The Buffer, for ``session-log-show``: kept after the session ends."""
        self.shown = True
        return self.open()

    def discard(self) -> None:
        """Close the Buffer unless it was shown."""
        b = self.buffer
        if b is not None and not self.shown:
            with run_as(self._core.owner):
                self._core.buffers.close(b)

    def write(self, tool: str, args: Any, result: ToolResult, seconds: float, allowed: Sequence[str] = ()) -> None:
        try:
            shown = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            shown = repr(type(args).__name__)
        stamp = time.strftime("%H:%M:%S")
        body = "\n".join(f"  {line}" for line in _describe(result).splitlines() or [""])
        permissions = f"  permissions: {_cut(', '.join(allowed))}\n" if allowed else ""
        entry = f"[{stamp}] {tool} {_cut(shown)} ({seconds * 1000:.0f} ms)\n{permissions}{body}\n"
        self.open().append_text(entry)

    def permission(self, permission: str, policy: str, outcome: str) -> None:
        """One prompt or deny decision of an Agent Permission."""
        self.open().append_text(f"[{time.strftime('%H:%M:%S')}] permission {permission}: {policy}, {_cut(outcome)}\n")

    def note(self, text: str) -> None:
        """A line about the session's connections, such as a bind or a refused one."""
        self.open().append_text(f"[{time.strftime('%H:%M:%S')}] {_cut(text)}\n")


# --- one session ---------------------------------------------------------------------------


_EXIT_MESSAGES = {
    DetachReason.STOPPED: "stopped by the user",
    DetachReason.EXIT: "kelpye exited",
    DetachReason.THREAD_CLOSED: "the thread was closed",
}


class SessionChannel:
    """One connection to a session; implements ``AgentChannel``. Its calls
    run as the session; closing it unbinds it (``AgentSession.unbind``)."""

    def __init__(self, session: AgentSession) -> None:
        self.session = session
        self.closed = False
        self.tasks: set[asyncio.Task[ToolResult]] = set()
        self._updates: asyncio.Queue[AgentUpdate | None] = asyncio.Queue()
        self._iterated = False
        self.sent: tuple[ToolSpec, ...] = tuple(session.manager.specs())

    @property
    def label(self) -> str:
        return self.session.label

    def tools(self) -> Sequence[ToolSpec]:
        return self.session.manager.specs()

    async def call(self, tool: str, args: JsonObject) -> ToolResult:
        if self.closed:
            raise RuntimeError("the Agent Session has ended")
        return await self.session.call(tool, args, self)

    async def updates(self) -> AsyncIterator[AgentUpdate]:
        if self._iterated:
            raise RuntimeError("updates can be iterated once")
        self._iterated = True
        while True:
            update = await self._updates.get()
            if update is None:
                return
            yield update
            if isinstance(update, Exit):
                return

    async def close(self) -> None:
        self.session.unbind(self)

    def finish(self, exit: Exit | None) -> None:
        """Stop this channel: cancel its calls, send ``exit`` if any, end ``updates``."""
        if self.closed:
            return
        self.closed = True
        current = asyncio.current_task()
        for task in self.tasks:
            if task is not current:
                task.cancel()
        if exit is not None:
            self._updates.put_nowait(exit)
        self._updates.put_nowait(None)

    def tools_changed(self) -> None:
        specs = tuple(self.session.manager.specs())
        if specs != self.sent and not self.closed:
            self.sent = specs
            self._updates.put_nowait(ToolsChanged(specs))


class AgentSession:
    """One Agent Session: its owner, info, Feed, log and channels.
    ``launched`` sessions outlive their channels; ``token`` and ``pid`` are
    the current launch token and the local process it was issued for.
    ``turn`` is its Thread's running turn, which its tool calls carry, and
    ``state`` its Thread's state, which the indicator shows."""

    def __init__(self, manager: AgentManager, owner: Owner, info: AgentSessionInfo, *, launched: bool) -> None:
        self.manager = manager
        self._core = manager.core
        self.owner = owner
        self.info = info
        self.launched = launched
        self.token: bytes | None = None
        self.pid: int | None = None
        self.turn: TurnId | None = None
        self.state: ThreadState | None = None
        self.channels: list[SessionChannel] = []
        self.feed = EventFeedImpl(self._core, owner.name)
        self.log = AgentLog(self._core, info.label)
        self.closed = False
        self._slots = asyncio.Semaphore(ui_agent.MAX_CALLS)
        self._pending = 0
        self._tasks: set[asyncio.Task[ToolResult]] = set()

    @property
    def label(self) -> str:
        return self.info.label

    # --- channels -----------------------------------------------------------------------

    def open_channel(self) -> SessionChannel:
        channel = SessionChannel(self)
        self.channels.append(channel)
        return channel

    def unbind(self, channel: SessionChannel) -> None:
        """``channel`` closed: a launched session only drops it; any other ends."""
        if not self.launched:
            self.end(DetachReason.DISCONNECTED)
            return
        if channel in self.channels:
            self.channels.remove(channel)
            channel.finish(None)
            self.log.note(f"a connection closed; {len(self.channels)} remain")

    def tools_changed(self) -> None:
        for channel in self.channels:
            channel.tools_changed()

    # --- ending ---------------------------------------------------------------------------

    def end(self, reason: DetachReason) -> None:
        """End the session: ``reason`` is AgentDetached's. Every reason but
        ``DISCONNECTED`` sends each channel ``Exit``. Its grants end with
        its owner, publishing nothing more.
        """
        if self.closed:
            return
        self.closed = True
        self.token = None
        current = asyncio.current_task()
        for task in self._tasks:
            if task is not current:
                task.cancel()
        self.feed.close()
        self.owner.close()
        self.manager.ended(self)
        self._core.publish(AgentDetached(scope=GLOBAL_PATH, session=self.owner.name, reason=reason), source=self.owner.name)
        message = _EXIT_MESSAGES.get(reason)
        for channel in self.channels:
            channel.finish(Exit(message) if message is not None else None)
        self.channels.clear()

    # --- one call ----------------------------------------------------------------------

    async def call(self, tool: str, args: JsonObject, via: SessionChannel) -> ToolResult:
        if self.closed:
            raise RuntimeError("the Agent Session has ended")
        if self._pending >= ui_agent.MAX_PENDING_CALLS:
            raise RuntimeError(f"more than {ui_agent.MAX_PENDING_CALLS} unfinished calls")
        self._pending += 1
        try:
            async with self._slots:
                await self._core.plugins.idle.wait()  # calls start only while no Reload runs
                if self.closed or via.closed:
                    raise RuntimeError("the Agent Session has ended")
                task = asyncio.get_running_loop().create_task(
                    self._call(tool, args), name=f"{self.label} {tool:.64}", context=contextvars.Context())
                for tasks in (self._tasks, via.tasks):
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
                try:
                    return await task
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    return error("the Agent Session ended during the call")
        finally:
            self._pending -= 1

    async def _call(self, tool: str, args: Any) -> ToolResult:
        started = time.monotonic()
        allowed: list[str] = []
        _allowed.set(allowed)
        result = await self._run(tool, args)
        if self._result_bytes(result) > ui_agent.MAX_RESULT_BYTES:
            result = error(f"the result of {tool} is larger than MAX_RESULT_BYTES")
        try:
            self.log.write(tool, args, result, time.monotonic() - started, allowed)
        except Exception:  # noqa: BLE001 - a failed log write mustn't lose the result
            log.exception("writing the Agent Log of %s failed", self.label)
        return result

    @staticmethod
    def _result_bytes(result: ToolResult) -> int:
        return sum(len(c.text.encode("utf-8", "surrogatepass")) if isinstance(c, TextContent) else len(c.data)
                   for c in result.content)

    async def _run(self, tool: str, args: Any) -> ToolResult:
        if not isinstance(args, Mapping):
            return error("the arguments must be a JSON object")
        try:
            encoded = json.dumps(args, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError):
            return error("the arguments aren't JSON")
        if len(encoded.encode("utf-8", "surrogatepass")) > ui_agent.MAX_ARGS_BYTES:
            return error("the arguments are larger than MAX_ARGS_BYTES")
        found = self.manager.tool(tool)
        if found is None:
            return error(f"no enabled tool named {tool!r:.70}")
        cls, plugin, registration = found
        try:
            spec = runtime_agent.tool_spec(cls)
            ui_agent.check_args(spec.input_schema, args)
            given = dict(args)
            client, view = self._targets(given) if cls.targets else (None, None)
        except ValueError as e:
            return error(str(e))
        core = self._core
        use = Use(PermissionInfo(cls.name, tool_consequence(cls), PermissionKind.TOOL, Provenance(plugin.name, GLOBAL)), registration,
                  lambda: self.manager.registration(cls.name), given)
        try:
            await core.agent_permissions.check(self.owner, use, client=client or core.clients.active(), unattended=False)
        except PermissionDenied as e:
            return error(str(e))
        with acting(self.owner):
            turn = self.turn
            cause = core.publish(AgentToolCalled(
                scope=GLOBAL_PATH, session=self.owner.name, tool=tool,
                client=client.id if client is not None else None, view=view.id if view is not None else None,
                turn=turn))
            ctx = ToolContext(PluginApiImpl(core, plugin, GLOBAL), self.info, cause or EventId(0), self.feed,
                              client.context if client is not None else None, view, turn)
            try:
                with core.bus.handling(cause) if cause is not None else nullcontext(), \
                        core.tracer.span(f"agent.{tool}", owner=self.owner.name):
                    result = await cls(core.extensions.tool_config(cls)).call(given, ctx)
            except Exception as e:  # noqa: BLE001 - the agent gets a one-line error result
                if not isinstance(e, (ValueError, LookupError, PermissionError, RuntimeError)):
                    log.warning("Agent Tool %s failed for %s", tool, self.label, exc_info=True)
                return error(str(e) or type(e).__name__)
        if not isinstance(result, ToolResult) or not all(
                isinstance(c, (TextContent, ImageContent)) for c in result.content):
            return error(f"{tool} returned something other than a ToolResult")
        return result

    def _targets(self, args: dict[str, Any]) -> tuple[ClientState | None, ViewImpl | None]:
        """Take ``client`` and ``view`` out of ``args`` and resolve them
        (runtime/agent.py, Targets). Raises ValueError for unknown ones."""
        clients = self._core.clients
        client_id, view_id = args.pop("client", None), args.pop("view", None)
        view = clients.view(ViewId(view_id)) if view_id is not None else None
        if view_id is not None and view is None:
            raise ValueError(f"no open View {view_id!r:.40}")
        client = clients.get(ClientId(client_id)) if client_id is not None else None
        if client_id is not None and client is None:
            raise ValueError(f"no attached Client {client_id!r:.40}")
        if client is None:
            client = view.client if view is not None else clients.active()
        if client is None:
            return None, None
        if view is None:
            view = client.layout.active
        elif view.client is not client:
            raise ValueError(f"View {view.id} isn't in Client {client.id}")
        elif (self._core.settings.get(core_settings.AGENT_FOCUS) == "follow" and view is not client.layout.active
              and view.focusable):  # follow never focuses an unfocusable View
            client.layout.focus(view)
        return client, view


# --- every session ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Launched:
    """A launched session and its first launch token."""

    session: AgentSession
    token: bytes


_KIND_NAMES = {PermissionKind.COMMAND: "a Command", PermissionKind.TOOL: "an Agent Tool",
               PermissionKind.ACP: "one of its own tools' kinds (advisory: it runs as you)"}


class AgentManager:
    """The core's Agent Sessions: attach, launch and bind, the tool list,
    the Feeds, the indicator, and asking the user about Agent Permissions."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.sessions: list[AgentSession] = []  # attach order
        self._numbers = count(1)
        self._attaching = False
        self._asks: dict[object, ClientState] = {}  # open asks, withdrawn by a Reload
        self._withdrawn: set[object] = set()
        self._logs: list[AgentLog] = []  # of every session, ended ones too, while their Buffer is open
        self._indicator: BufferImpl | None = None
        registrar = RegistrarImpl(core, core.owner, GLOBAL)
        registrar.subscribe(ViewClosed, lambda r: self._repair())
        registrar.subscribe(BufferClosed, lambda r: self._repair())

    # --- tools ----------------------------------------------------------------------

    def specs(self) -> list[ToolSpec]:
        """The advertised tools: enabled and not denied, in registration order."""
        out = []
        permissions = self.core.agent_permissions
        for cls, _, _ in self.core.extensions.agent_tools():
            if permissions.decide(cls.name).policy == "deny":
                continue
            try:
                out.append(runtime_agent.tool_spec(cls))
            except Exception:  # noqa: BLE001 - checked at registration; never breaks the list
                log.warning("Agent Tool %s has no valid spec", cls.name, exc_info=True)
        return out

    def tool(self, name: str) -> tuple[type[AgentTool], Owner, object] | None:
        """The enabled tool ``name``, denied or not: a denied call is refused by its Permission check."""
        return next((t for t in self.core.extensions.agent_tools() if t[0].name == name), None)

    def registration(self, name: str) -> object | None:
        found = self.tool(name)
        return found[2] if found is not None else None

    def tools_changed(self) -> None:
        """The tool list may have changed; a Reload sends one update once it ends."""
        if self.core.plugins.reloading:
            return
        for s in self.sessions:
            s.tools_changed()

    # --- attach ---------------------------------------------------------------------

    async def attach(self, hello: AgentHello, peer: Peer | None) -> SessionChannel:
        """``Core.attach_agent`` without a token, once the protocol version
        matched: the ``agent-attach`` Permission decides, asking yes or no
        under ``prompt``."""
        if not self.specs():
            raise AgentRefused("no Agent Tool is enabled and allowed by agent.permissions")
        if len(self.sessions) >= ui_agent.MAX_SESSIONS:
            raise AgentRefused(f"{ui_agent.MAX_SESSIONS} Agent Sessions are already attached")
        d = self.core.agent_permissions.decide(ATTACH.name)
        attrs = {"kelpye.agent.permission": ATTACH.name, "kelpye.agent.policy": d.policy}
        if d.key is not None:
            attrs["kelpye.agent.key"] = d.key
        if d.provenance is not None and d.provenance.file is not None:
            attrs["kelpye.agent.file"] = d.provenance.file
        with self.core.tracer.span("agent.permission", owner="core", event=None, **attrs) as span:
            if d.policy == "deny":
                span.set_core("kelpye.agent.answer", "none")
                raise AgentRefused(f"agent.permissions denies {ATTACH.name}")
            if d.policy == "prompt":
                allowed = await self._ask_attach(hello, peer)
                span.set_core("kelpye.agent.answer", "once" if allowed else "no")
                if not allowed:
                    raise AgentRefused("the user didn't allow the attach")
            else:
                span.set_core("kelpye.agent.answer", "none")
        if len(self.sessions) >= ui_agent.MAX_SESSIONS:
            raise AgentRefused(f"{ui_agent.MAX_SESSIONS} Agent Sessions are already attached")
        return self._start(hello.name, hello.version, peer, launched=False).open_channel()

    # --- launch and bind (runtime/agent_threads.py) ------------------------------------

    def launch_session(self, server: str, thread: ThreadId, *, actor: Owner | None) -> Launched:
        """Start a launched session for ``thread`` from ``agent.servers[server]``,
        labelled with ``server``. Launching is the approval: only ``deny`` of
        ``agent-attach`` refuses. Raises LaunchRefused."""
        with self.core.tracer.span("agent.launch", owner="core", event=None,
                                   **{"kelpye.agent.permission": ATTACH.name}) as span:
            try:
                if actor is not None and actor.agent_session:
                    raise LaunchRefused(LaunchRefusal.AGENT_ACTOR, "an Agent Session can't launch an agent")
                if server not in self.core.settings.get(core_settings.AGENT_SERVERS):
                    raise LaunchRefused(LaunchRefusal.UNKNOWN_SERVER, f"{server!r:.40} isn't in agent.servers")
                d = self.core.agent_permissions.decide(ATTACH.name)
                span.set_core("kelpye.agent.policy", d.policy)
                if d.policy == "deny":
                    raise LaunchRefused(LaunchRefusal.ATTACH_DENIED, f"agent.permissions denies {ATTACH.name}")
                if len(self.sessions) >= ui_agent.MAX_SESSIONS:
                    raise LaunchRefused(LaunchRefusal.TOO_MANY_SESSIONS,
                                        f"{ui_agent.MAX_SESSIONS} Agent Sessions are already attached")
            except LaunchRefused as e:
                span.set_core("kelpye.agent.outcome", e.reason.value)
                raise
            span.set_core("kelpye.agent.outcome", "launched")
        session = self._start(server, "", None, launched=True, server=server, thread=thread)
        session.token = secrets.token_bytes(ui_agent.TOKEN_BYTES)
        session.log.note(f"launched from agent.servers[{server!r}] for thread {thread}")
        return Launched(session, session.token)

    def set_process(self, session: AgentSession, pid: int | None) -> bytes:
        """A new process was started for ``session``: its local ``pid``, or
        None when there is none on this machine. Returns a new token; the
        old one stops working."""
        if session.closed or not session.launched:
            raise ValueError(f"{session.label} isn't a live launched session")
        session.pid = pid
        session.token = secrets.token_bytes(ui_agent.TOKEN_BYTES)
        session.log.note(f"agent process {pid if pid is not None else '(not local)'}; its launch token replaced")
        return session.token

    async def bind(self, token: bytes, peer: Peer | None) -> SessionChannel:
        """``Core.attach_agent`` with a token: a new channel to the launched
        session holding it, without asking. Raises AgentRefused for an
        unknown or replaced token, a peer not descended from the session's
        local process, or ``MAX_CHANNELS_PER_SESSION``."""
        found: AgentSession | None = None
        for s in self.sessions:  # compare against every token, in constant time each
            if s.token is not None and hmac.compare_digest(s.token, token):
                found = s
        with self.core.tracer.span("agent.bind", owner=found.owner.name if found else "core", event=None) as span:
            if found is None:
                span.set_core("kelpye.agent.outcome", "unknown-token")
                log.warning("refused an agent bind: unknown or replaced launch token")
                raise AgentRefused("unknown or replaced launch token")
            how = self._descends(found, peer)
            if how is None:
                span.set_core("kelpye.agent.outcome", "not-descendant")
                found.log.note(f"refused a connection with this session's token: peer {_pid(peer)} doesn't descend "
                               f"from the agent process {found.pid}")
                raise AgentRefused("the connecting process doesn't descend from the launched agent")
            if len(found.channels) >= ui_agent.MAX_CHANNELS_PER_SESSION:
                span.set_core("kelpye.agent.outcome", "too-many-channels")
                found.log.note(f"refused a connection: {ui_agent.MAX_CHANNELS_PER_SESSION} are already bound")
                raise AgentRefused(f"{ui_agent.MAX_CHANNELS_PER_SESSION} connections are already bound to the session")
            span.set_core("kelpye.agent.outcome", "bound")
        found.log.note(f"bound a connection from pid {_pid(peer)}: {how}")
        return found.open_channel()

    @staticmethod
    def _descends(session: AgentSession, peer: Peer | None) -> str | None:
        """How ``peer`` passes the ancestry check for ``session``, or None if it fails."""
        if session.pid is None:
            return "no local agent process to check against; accepted by token alone"
        if peer is None:
            return None
        if peer.ancestors is None:
            return "this platform can't tell process ancestry; accepted by token alone"
        if session.pid == peer.pid or session.pid in peer.ancestors:
            return f"descends from the agent process {session.pid}"
        return None

    def close(self, session: AgentSession, reason: DetachReason) -> None:
        """End ``session``, e.g. when its Thread closes (``THREAD_CLOSED``)."""
        session.end(reason)

    def set_state(self, session: AgentSession, state: ThreadState | None) -> None:
        """Its Thread's state, shown in the indicator while running or waiting for the user."""
        if session.state is not state:
            session.state = state
            self._show_indicators()

    async def resolve_server(self, server: str, host: Host,
                             workspace: Workspace | None) -> tuple[ResolvedProgram, AgentServer]:
        """The program to start ``agent.servers[server]`` on ``host`` for
        ``workspace``, resolved as ``hosts/programs.py`` does (``PATH``
        inside an untrusted ``workspace`` skipped), and its entry. A program
        still inside the untrusted Workspace starts only once the user agrees
        on the active Client (``Workspaces.ask_trust``). Raises LaunchRefused:
        UNKNOWN_SERVER, NOT_FOUND, UNTRUSTED_DECLINED or NO_CLIENT_TO_ASK."""
        entry = self.core.settings.get(core_settings.AGENT_SERVERS).get(server)
        if entry is None:
            raise LaunchRefused(LaunchRefusal.UNKNOWN_SERVER, f"{server!r:.40} isn't in agent.servers")
        untrusted = workspace.root.path if workspace is not None and not self.core.workspaces.is_trusted(workspace) \
            else None
        found = await resolve_program(host, entry.argv, entry.env, untrusted)
        if found is None:
            raise LaunchRefused(LaunchRefusal.NOT_FOUND, entry.argv[0])
        if found.inside and workspace is not None:
            client = self.core.clients.active()
            choice = None if client is None else await self.core.workspaces.ask_trust(
                client.prompt, f"the agent server {server}", workspace.root, found, workspace)
            inside = f"{found.real} is inside the untrusted Workspace {workspace.root.path}"
            if choice is None:
                raise LaunchRefused(LaunchRefusal.NO_CLIENT_TO_ASK, inside)
            if choice is TrustChoice.DONT:
                raise LaunchRefused(LaunchRefusal.UNTRUSTED_DECLINED, inside)
        return found, entry

    async def _ask_attach(self, hello: AgentHello, peer: Peer | None) -> bool:
        if self._attaching:
            raise AgentRefused("another attach is already waiting for approval")
        client = self.core.clients.active()
        if client is None:
            raise AgentRefused("no Client is attached to ask the user")
        if not client.prompt.free:
            raise AgentRefused("the Client already has an active prompt")
        self._attaching = True
        try:
            answer = await self._typed(client, "*agent attach*", _facts(hello, peer),
                                       f"Allow agent {hello.name} to use kelpye? ", ("no", "yes"))
        finally:
            self._attaching = False
        return answer == "yes"

    # --- Agent Permission asks -------------------------------------------------------------

    async def ask_permission(self, client: ClientState, root: Owner, use: Use) -> Answer | None:
        """Ask on ``client`` whether ``root`` may make this use of a Permission:
        "no", "once" or "session" (C-g and ``ATTACH_SECONDS`` passing are
        "no"); None when a Reload withdrew the ask."""
        info = use.info
        label = root.label or root.name
        kind = _KIND_NAMES[info.kind]
        replacing = f", replacing {use.replaces}'s" if use.replaces is not None else ""
        lines = [f"{label} asks to use {info.name}, {kind} provided by {info.provenance.source}{replacing}:",
                 f"  {info.consequence or '(no description)'}", "", "With the arguments:",
                 f"  {shown_args(use.args)}"]
        if info.name == config_reload.name and getattr(use.provider, "owner", None) is self.core.owner:
            changed = self.core.plugins.changed_since_load()
            shown = [f"  {f}" for f in changed[:MAX_SHOWN_FILES]]
            if len(changed) > MAX_SHOWN_FILES:
                shown.append(f"  and {len(changed) - MAX_SHOWN_FILES} more")
            lines += ["", "Config files changed since the last load:", *(shown or ["  none"])]
        lines += ["", "no: refuse this use. once: allow this one use, with these arguments.",
                  f"{SESSION}: allow {info.name} until the session ends or you revoke it",
                  "(findandpick picker=agent-permissions).", "Type once or session to choose; RET answers."]
        answer = await self._typed(client, "*agent permission*", "\n".join(lines) + "\n",
                                   f"Allow {label} {info.name}? ", ("no", "once", SESSION))
        if answer is None:
            return None
        return "session" if answer == SESSION else "once" if answer == "once" else "no"

    async def _typed(self, client: ClientState, name: str, facts_text: str, question: str,
                     choices: tuple[str, ...]) -> str | None:
        """Ask on ``client`` with a prompt only the user's typing answers,
        beside a float of ``facts_text``: the chosen label, the first
        (``choices[0]``, selected first) for C-g, ``ATTACH_SECONDS``
        passing or the client going away, and None if a Reload withdrew it.
        The input filters ``choices`` by substring."""
        core = self.core
        candidates = [Candidate(c, c) for c in choices]

        async def matching(text: str) -> list[Candidate[str]]:
            typed = text.strip().casefold()
            return [c for c in candidates if typed in c.label.casefold()]

        with run_as(core.owner):  # the core's own question, not the agent's
            facts = core.buffers.create(name, text=facts_text, listed=False, read_only=True)
            facts.user_closes = True
            core.settings.set_value(core.owner, core_settings.FOCUSABLE, False, facts.scope)
            token = object()
            try:
                client.layout.float(facts, AtCenter(), width=0.8)
                self._asks[token] = client
                async with asyncio.timeout(ui_agent.ATTACH_SECONDS):
                    # Awaited in this task, so a run waiting here is parked like any prompt.
                    pick = await client.prompt.pick(question, matching, filter=False, answerer=ui_prompt.USER,
                                                    accept_delay=APPROVAL_DELAY)
                return pick.values[0] if pick.values else choices[0]
            except (PromptCancelled, TimeoutError):
                return None if token in self._withdrawn else choices[0]
            finally:
                self._asks.pop(token, None)
                self._withdrawn.discard(token)
                core.buffers.close(facts)

    def withdraw_asks(self) -> None:
        """A Reload started: withdraw every open ask, as a denial."""
        for token, client in list(self._asks.items()):
            self._withdrawn.add(token)
            client.prompt.quit()  # the Client's active prompt is this ask

    # --- Agent Permission records ----------------------------------------------------------

    def log_permission(self, root: Owner, permission: str, policy: str, outcome: str) -> None:
        """A prompt or deny decision, as an entry of the session's Agent Log."""
        session = self._session(root)
        if session is not None:
            try:
                session.log.permission(permission, policy, outcome)
            except Exception:  # noqa: BLE001 - a failed log write mustn't change the decision
                log.exception("writing the Agent Log of %s failed", session.label)

    def note_allowed(self, root: Owner, permission: str, how: str) -> None:
        """An allowed check, summarised in the entry of the tool call it is part of."""
        allowed = _allowed.get()
        if allowed is not None:
            allowed.append(f"{permission} {how}")

    def grants_changed(self, root: Owner) -> None:
        session = self._session(root)
        if session is not None:
            session.info = replace(session.info, grants=self.core.agent_permissions.held(root))
        self._show_indicators()

    def _session(self, root: Owner) -> AgentSession | None:
        return next((s for s in self.sessions if s.owner is root), None)

    # --- sessions ---------------------------------------------------------------------

    def _start(self, name: str, version: str, peer: Peer | None, *, launched: bool, server: str | None = None,
               thread: ThreadId | None = None) -> AgentSession:
        n = next(self._numbers)
        label = f"agent:{name}#{n}"
        owner = self.core.owner.child(f"agent-{n}", label, agent_session=True)
        info = AgentSessionInfo(owner.name, label, name, version, peer, time.time(), thread=thread, server=server)
        session = AgentSession(self, owner, info, launched=launched)
        self.sessions.append(session)
        self._logs = [g for g in self._logs if g.buffer is not None]
        self._logs.append(session.log)
        session.log.open()
        self.core.publish(AgentAttached(scope=GLOBAL_PATH, session=owner.name, label=label), source=owner.name)
        self._show_indicators()
        return session

    def ended(self, session: AgentSession) -> None:
        if session in self.sessions:
            self.sessions.remove(session)
        for client in self.core.clients.all():
            client.prompt.ended(session.owner)
        session.log.discard()
        self._show_indicators()

    def close_all(self) -> None:
        """The core is shutting down."""
        for s in list(self.sessions):
            s.end(DetachReason.EXIT)

    # --- the Event Feeds -----------------------------------------------------------------

    def published(self, id: EventId) -> None:
        record = self.core.bus.get(id)
        if record is None:
            return  # over the depth limit: never logged or delivered
        for s in self.sessions:
            s.feed.add(record)

    # --- sessions, for commands --------------------------------------------------------

    def session_of(self, owner: Owner | None) -> AgentSession | None:
        """The session ``owner`` is, or acts within."""
        return next((s for s in self.sessions if owner is not None and owner.within(s.owner)), None)

    def logs(self) -> list[AgentLog]:
        """Agent Logs whose Buffer is still open, oldest session first."""
        return [g for g in self._logs if g.buffer is not None]

    # --- the indicator --------------------------------------------------------------------

    def client_attached(self, client: ClientState) -> None:
        self._show_indicators()

    def _repair(self) -> None:
        """Show the indicator again after a View or Buffer closed, in case
        it was the indicator's (``float`` is idempotent)."""
        if self.sessions:
            self._show_indicators()

    def _show_indicators(self) -> None:
        """Every Client shows one core-owned float at its top-right corner
        listing the attached sessions' labels, each followed by the Permissions
        it holds for the session; with none, it goes away."""
        core = self.core
        labels = [line for s in self.sessions
                  for line in (s.label + _SHOWN_STATES.get(s.state, ""), *(f"  +{g}" for g in sorted(s.info.grants)))]
        clients = [c for c in core.clients.all() if not c.closed]
        if not labels:
            buffer, self._indicator = self._indicator, None
            if buffer is not None and not buffer.closed:
                core.buffers.close(buffer)
            return
        text = "\n".join(labels)
        width, height = max(len(label) for label in labels), len(labels)
        with run_as(core.owner):
            buffer = self._indicator
            if buffer is None or buffer.closed:
                buffer = core.buffers.create("*agents*", listed=False, read_only=True)
                buffer.user_closes = True
                core.settings.set_value(core.owner, core_settings.FOCUSABLE, False, buffer.scope)
                self._indicator = buffer
            if str(buffer.text) != text:
                buffer.reset_text(text)
            anchor = AtCorner(Corner.TOP_RIGHT)
            for client in clients:
                client.layout.float(buffer, anchor, width=width, height=height, face="owner-label")


_SHOWN_STATES: dict[ThreadState | None, str] = {ThreadState.RUNNING: " (running)", ThreadState.NEEDS_YOU: " (needs you)"}


def _pid(peer: Peer | None) -> str:
    return str(peer.pid) if peer is not None else "(in process)"


def _facts(hello: AgentHello, peer: Peer | None) -> str:
    """What the attach prompt shows about the agent, each fact cut to ``MAX_FACT_CHARS``."""

    def fact(name: str, value: object, how: str) -> str:
        return f"  {name}: {str(value)[:MAX_FACT_CHARS]} ({how})"

    lines = ["An agent asks to attach to kelpye.", "",
             fact("name", hello.name, "self-reported"), fact("version", hello.version or "-", "self-reported")]
    if peer is not None:
        lines.append(fact("pid", peer.pid, "reported"))
        if peer.cwd:
            lines.append(fact("cwd", peer.cwd, "reported"))
        if peer.parent_pid is not None:
            lines.append(fact("parent pid", peer.parent_pid, "reported"))
        if peer.parent_command:
            lines.append(fact("parent command", " ".join(peer.parent_command), "reported"))
    lines += ["", "If you allow it, the agent can use what agent.permissions allows; for anything",
              "set to prompt it asks you first. It can't change kelpye's running configuration,",
              "beyond the padding, outline and rounding of its own views.",
              "Answer by typing: y RET or n RET."]
    return "\n".join(lines) + "\n"
