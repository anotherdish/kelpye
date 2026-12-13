"""Agent Sessions (runtime/agent.py, ui/agent.py): attach approval, each
session's channel, tool dispatch, Event Feed and Agent Log, and the
indicator every Client shows while a session is attached.

A session is the core's sub-owner ``core:agent-<n>``, so it survives a
Reload, and everything it creates closes with it. A tool call runs in its
own task, in a fresh context, acting as the session: the Plugin that
registered the tool can unload meanwhile without cancelling it, and the
call's Events and Command runs carry the session as ``source`` and its
``AgentToolCalled`` as Cause.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from itertools import count
from typing import TYPE_CHECKING, Any, Literal

from pye.implementations.core.owners import Owner, acting, run_as
from pye.implementations.core.registrar import PluginApiImpl, RegistrarImpl
from pye.interfaces import core_settings
from pye.interfaces.config.scope import DEFAULT, USER
from pye.interfaces.runtime import agent as runtime_agent
from pye.interfaces.runtime.agent import (
    LOG_ENTRY_BYTES,
    AgentAttached,
    AgentDetached,
    AgentSessionInfo,
    AgentTool,
    AgentToolCalled,
    FeedPage,
    ToolContext,
    tool_name,
)
from pye.interfaces.runtime.events import (
    BufferClosed,
    CommandInvoked,
    Event,
    EventId,
    EventRecord,
    KeyInput,
    KeyPending,
    ViewClosed,
)
from pye.interfaces.ui import agent as ui_agent
from pye.interfaces.ui.agent import (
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
from pye.interfaces.ui.client import ClientId, Exit
from pye.interfaces.ui.prompt import PromptCancelled
from pye.interfaces.ui.view import AtCenter, AtCorner, Corner, ViewId

if TYPE_CHECKING:
    from pye.implementations.core.buffer import BufferImpl
    from pye.implementations.core.clients import ClientState
    from pye.implementations.core.core import Core
    from pye.implementations.core.view import ViewImpl

log = logging.getLogger("pye.agents")

GLOBAL = (USER, DEFAULT)
APPROVAL_DELAY = 1.0
"""Seconds after the attach prompt appears or changes during which accepting it does nothing."""
MAX_FACT_CHARS = 200
"""Each fact the attach prompt shows about the agent, cut to this."""
MAX_ERROR_CHARS = 500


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
        size = self._core.settings.get(core_settings.AGENT_FEED_SIZE, GLOBAL)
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
    """One session's ``*<label>*`` Buffer: read-only, owned by the core, and
    closable only by the user. Made again if the user closed it while the
    session still calls tools."""

    def __init__(self, core: Core, label: str) -> None:
        self._core = core
        self.label = label
        self._buffer: BufferImpl | None = None

    @property
    def buffer(self) -> BufferImpl | None:
        b = self._buffer
        return b if b is not None and not b.closed else None

    def open(self) -> BufferImpl:
        b = self.buffer
        if b is None:
            with run_as(self._core.owner):
                b = self._core.buffers.create(f"*{self.label}*", read_only=True)
            b.user_closes = True
            self._buffer = b
        return b

    def write(self, tool: str, args: Any, result: ToolResult, seconds: float) -> None:
        try:
            shown = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            shown = repr(type(args).__name__)
        stamp = time.strftime("%H:%M:%S")
        body = "\n".join(f"  {line}" for line in _describe(result).splitlines() or [""])
        entry = f"[{stamp}] {tool} {_cut(shown)} ({seconds * 1000:.0f} ms)\n{body}\n"
        self.open().append_text(entry)


# --- one session ---------------------------------------------------------------------------


class AgentSession:
    """One attached Agent Session; implements ``AgentChannel``."""

    def __init__(self, manager: AgentManager, owner: Owner, info: AgentSessionInfo) -> None:
        self._manager = manager
        self._core = manager.core
        self.owner = owner
        self.info = info
        self.feed = EventFeedImpl(self._core, owner.name)
        self.log = AgentLog(self._core, info.label)
        self.closed = False
        self._slots = asyncio.Semaphore(ui_agent.MAX_CALLS)
        self._pending = 0
        self._tasks: set[asyncio.Task[ToolResult]] = set()
        self._updates: asyncio.Queue[AgentUpdate | None] = asyncio.Queue()
        self._iterated = False
        self.sent: tuple[ToolSpec, ...] = tuple(manager.specs())

    # --- AgentChannel ----------------------------------------------------------------

    @property
    def label(self) -> str:
        return self.info.label

    def tools(self) -> Sequence[ToolSpec]:
        return self._manager.specs()

    async def call(self, tool: str, args: JsonObject) -> ToolResult:
        if self.closed:
            raise RuntimeError("the Agent Session has ended")
        if self._pending >= ui_agent.MAX_PENDING_CALLS:
            raise RuntimeError(f"more than {ui_agent.MAX_PENDING_CALLS} unfinished calls")
        self._pending += 1
        try:
            async with self._slots:
                await self._core.plugins.idle.wait()  # calls start only while no Reload runs
                if self.closed:
                    raise RuntimeError("the Agent Session has ended")
                task = asyncio.get_running_loop().create_task(
                    self._call(tool, args), name=f"{self.label} {tool:.64}", context=contextvars.Context())
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
                try:
                    return await task
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                    return error("the Agent Session ended during the call")
        finally:
            self._pending -= 1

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
        self.end("disconnected")

    # --- ending and updates ------------------------------------------------------------

    def end(self, reason: Literal["stopped", "disconnected", "exit"]) -> None:
        """End the session: ``reason`` is AgentDetached's. Every reason but
        ``disconnected`` (the channel's own ``close``) sends ``Exit``.
        """
        if self.closed:
            return
        self.closed = True
        current = asyncio.current_task()
        for task in list(self._tasks):
            if task is not current:
                task.cancel()
        self.feed.close()
        self.owner.close()
        self._manager.ended(self)
        self._core.publish(AgentDetached(scope=GLOBAL, session=self.owner.name, reason=reason), source=self.owner.name)
        if reason != "disconnected":
            message = "stopped by the user" if reason == "stopped" else "pye exited"
            self._updates.put_nowait(Exit(message))
        self._updates.put_nowait(None)

    def tools_changed(self) -> None:
        specs = tuple(self._manager.specs())
        if specs != self.sent and not self.closed:
            self.sent = specs
            self._updates.put_nowait(ToolsChanged(specs))

    # --- one call ----------------------------------------------------------------------

    async def _call(self, tool: str, args: Any) -> ToolResult:
        started = time.monotonic()
        result = await self._run(tool, args)
        if self._result_bytes(result) > ui_agent.MAX_RESULT_BYTES:
            result = error(f"the result of {tool} is larger than MAX_RESULT_BYTES")
        try:
            self.log.write(tool, args, result, time.monotonic() - started)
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
        found = self._manager.tool(tool)
        if found is None:
            return error(f"no enabled tool named {tool!r:.70}")
        cls, plugin = found
        try:
            spec = runtime_agent.tool_spec(cls)
            ui_agent.check_args(spec.input_schema, args)
            given = dict(args)
            client, view = self._targets(given) if cls.targets else (None, None)
        except ValueError as e:
            return error(str(e))
        core = self._core
        with acting(self.owner):
            cause = core.publish(AgentToolCalled(
                scope=GLOBAL, session=self.owner.name, tool=tool,
                client=client.id if client is not None else None, view=view.id if view is not None else None))
            ctx = ToolContext(PluginApiImpl(core, plugin, USER), self.info, cause or EventId(0), self.feed,
                              client.context if client is not None else None, view)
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
        elif self._core.settings.get(core_settings.AGENT_FOCUS, view.scope) == "follow" and view is not client.layout.active:
            client.layout.focus(view)
        return client, view


# --- every session ------------------------------------------------------------------------


class AgentManager:
    """The core's Agent Sessions: attach, the tool list, the Feeds and the indicator."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.sessions: list[AgentSession] = []  # attach order
        self._numbers = count(1)
        self._asking = False
        self._logs: list[AgentLog] = []  # of every session, ended ones too, while their Buffer is open
        self._indicator: BufferImpl | None = None
        self._indicators: dict[ClientId, ViewImpl] = {}
        at = RegistrarImpl(core, core.owner, USER)
        at.subscribe(ViewClosed, lambda r: self._repair(view=r.event.view))
        at.subscribe(BufferClosed, lambda r: self._repair(buffer=r.event.buffer))

    # --- tools ----------------------------------------------------------------------

    def specs(self) -> list[ToolSpec]:
        """The enabled tools, in registration order."""
        out = []
        for cls, _ in self.core.extensions.agent_tools():
            try:
                out.append(runtime_agent.tool_spec(cls))
            except Exception:  # noqa: BLE001 - checked at registration; never breaks the list
                log.warning("Agent Tool %s has no valid spec", cls.name, exc_info=True)
        return out

    def tool(self, name: str) -> tuple[type[AgentTool], Owner] | None:
        for cls, owner in self.core.extensions.agent_tools():
            if tool_name(cls) == name:
                return cls, owner
        return None

    def tools_changed(self) -> None:
        """The tool list may have changed; a Reload sends one update once it ends."""
        if self.core.plugins.reloading:
            return
        for s in self.sessions:
            s.tools_changed()

    # --- attach ---------------------------------------------------------------------

    async def attach(self, hello: AgentHello, peer: Peer | None) -> AgentSession:
        """``Core.attach_agent``, once the protocol version matched."""
        if not self.specs():
            raise AgentRefused("no Agent Tool is enabled")
        if len(self.sessions) >= ui_agent.MAX_SESSIONS:
            raise AgentRefused(f"{ui_agent.MAX_SESSIONS} Agent Sessions are already attached")
        if self._asking:
            raise AgentRefused("another attach is already waiting for approval")
        client = self.core.clients.active()
        if client is None:
            raise AgentRefused("no Client is attached to ask the user")
        if not client.prompt.free:
            raise AgentRefused("the Client already has an active prompt")
        self._asking = True
        try:
            allowed = await self._ask(client, hello, peer)
        finally:
            self._asking = False
        if not allowed:
            raise AgentRefused("the user didn't allow the attach")
        if len(self.sessions) >= ui_agent.MAX_SESSIONS:
            raise AgentRefused(f"{ui_agent.MAX_SESSIONS} Agent Sessions are already attached")
        return self._start(hello, peer)

    async def _ask(self, client: ClientState, hello: AgentHello, peer: Peer | None) -> bool:
        """Ask on ``client`` with a prompt only the user's typing answers,
        beside a float of what the agent reported. False for no, C-g,
        ``ATTACH_SECONDS`` passing or the client going away."""
        core = self.core
        with run_as(core.owner):
            facts = core.buffers.create("*agent attach*", text=_facts(hello, peer), listed=False, read_only=True)
            facts.user_closes = True
            client.layout.float(facts, AtCenter(), width=0.8)
            try:
                with core.tracer.span("agent.attach", owner="core"):
                    return await asyncio.wait_for(
                        client.prompt.confirm_typed(f"Allow agent {hello.name} to use pye? ",
                                                    accept_delay=APPROVAL_DELAY),
                        ui_agent.ATTACH_SECONDS)
            except (PromptCancelled, TimeoutError):
                return False
            finally:
                core.buffers.close(facts)

    def _start(self, hello: AgentHello, peer: Peer | None) -> AgentSession:
        n = next(self._numbers)
        label = f"agent:{hello.name}#{n}"
        owner = self.core.owner.child(f"agent-{n}", label, agent_session=True)
        info = AgentSessionInfo(owner.name, label, hello.name, hello.version, peer, time.time())
        session = AgentSession(self, owner, info)
        self.sessions.append(session)
        self._logs = [g for g in self._logs if g.buffer is not None]
        self._logs.append(session.log)
        session.log.open()
        self.core.publish(AgentAttached(scope=GLOBAL, session=owner.name, label=label), source=owner.name)
        self._show_indicators()
        return session

    def ended(self, session: AgentSession) -> None:
        if session in self.sessions:
            self.sessions.remove(session)
        self._show_indicators()

    def close_all(self) -> None:
        """The core is shutting down."""
        for s in list(self.sessions):
            s.end("exit")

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

    def _repair(self, *, view: ViewId | None = None, buffer: Any = None) -> None:
        if (view is not None and any(v.id == view for v in self._indicators.values())) or (
                buffer is not None and self._indicator is not None and self._indicator.id == buffer):
            self._show_indicators()

    def _show_indicators(self) -> None:
        """Every Client shows one core-owned float at its top-right corner
        listing the attached sessions' labels; with none, it goes away."""
        core = self.core
        labels = [s.label for s in self.sessions]
        clients = [c for c in core.clients.all() if not c.closed]
        self._indicators = {k: v for k, v in self._indicators.items() if any(c.id == k for c in clients)}
        if not labels:
            buffer, self._indicator = self._indicator, None
            self._indicators.clear()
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
                self._indicator = buffer
            if str(buffer.text) != text:
                buffer.reset_text(text)
            anchor = AtCorner(Corner.TOP_RIGHT)
            for client in clients:
                view = self._indicators.get(client.id)
                if view is not None and client.layout.contains(view) and view.buffer is buffer:
                    client.layout.place(view, anchor, width=width, height=height)
                else:
                    self._indicators[client.id] = client.layout.float(
                        buffer, anchor, width=width, height=height, face="owner-label")


def _facts(hello: AgentHello, peer: Peer | None) -> str:
    """What the attach prompt shows about the agent, each fact cut to ``MAX_FACT_CHARS``."""

    def fact(name: str, value: object, how: str) -> str:
        return f"  {name}: {str(value)[:MAX_FACT_CHARS]} ({how})"

    lines = ["An agent asks to attach to pye.", "",
             fact("name", hello.name, "self-reported"), fact("version", hello.version or "-", "self-reported")]
    if peer is not None:
        lines.append(fact("pid", peer.pid, "reported"))
        if peer.cwd:
            lines.append(fact("cwd", peer.cwd, "reported"))
        if peer.parent_pid is not None:
            lines.append(fact("parent pid", peer.parent_pid, "reported"))
        if peer.parent_command:
            lines.append(fact("parent command", " ".join(peer.parent_command), "reported"))
    lines += ["", "If you allow it, the agent can do anything in pye that you can,",
              "except change its configuration. Answer by typing: y RET or n RET."]
    return "\n".join(lines) + "\n"
