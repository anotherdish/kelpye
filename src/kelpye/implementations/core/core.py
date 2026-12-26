"""The composition root: ``Core`` and ``start_core`` (WP1, runtime kernel).

Services are plain attributes. Every component keeps only
``self.core`` and looks its siblings up at each use, so replacing or
wrapping ``core.buffers`` (or patching a method) takes effect everywhere.
Agent Sessions are the core's (``agents``), so they outlive a Reload.

``publish`` is the only path to the bus and ``spawn`` the only way the
core starts a task on someone's behalf.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from pathlib import Path
from typing import Any

from kelpye._native import RopeStorage
from kelpye.implementations.conversations.manager import AgentSessionsImpl
from kelpye.implementations.core import builtins, requirements, workspace_commands
from kelpye.implementations.core.activities import ActivitiesImpl
from kelpye.implementations.core.agent_permissions import AgentPermissionsImpl
from kelpye.implementations.core.agents import AgentManager, SessionChannel
from kelpye.implementations.core.buffer_types import BufferTypesImpl
from kelpye.implementations.core.buffers import Buffers
from kelpye.implementations.core.clients import ClientRegistry
from kelpye.implementations.core.commands import CommandRegistry
from kelpye.implementations.core.decorations import DecorationRegistry
from kelpye.implementations.core.embeds import EmbedRegistry
from kelpye.implementations.core.extensions import ExtensionManager
from kelpye.implementations.core.frame import FrameBuilder
from kelpye.implementations.core.hosts import HostManager
from kelpye.implementations.core.implementations.bus.queued import QueuedEventBus
from kelpye.implementations.core.implementations.codec.utf8 import Utf8Codec
from kelpye.implementations.core.implementations.history.tree import TreeHistory
from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.implementations.core.interfaces.storage import TextStorage
from kelpye.implementations.core.keys import KeyRegistry
from kelpye.implementations.core.notifications import SETTINGS as NOTIFICATION_SETTINGS
from kelpye.implementations.core.notifications import Notifications
from kelpye.implementations.core.owners import Owner, actor, actor_name, command_body, run_as, secret_input
from kelpye.implementations.core.plugins import PluginManager
from kelpye.implementations.core.providers import Providers
from kelpye.implementations.core.python_shell import PythonShellImpl
from kelpye.implementations.core.requirements import RequirementsImpl
from kelpye.implementations.core.scopes import ScopeTargets
from kelpye.implementations.core.services import Services
from kelpye.implementations.core.settings import SettingsStore
from kelpye.implementations.core.terminals import LiveTerminalsImpl
from kelpye.implementations.core.tunnels import TunnelManager
from kelpye.implementations.core.view_types import ViewTypesImpl
from kelpye.implementations.core.visits import VisitingImpl, Visits
from kelpye.implementations.core.workspaces import WorkspacesImpl
from kelpye.interfaces import core_settings
from kelpye.interfaces.runtime.events import Event, EventId, PromptChanged
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import AgentHello, AgentRefused, Peer
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Hello, ProtocolMismatch, Session
from kelpye.interfaces.ui.embed import EmbedKind
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.visit import Visit

log = logging.getLogger("kelpye.core")

EVENT_LOG_SIZE = 10_000

TASK_GRACE = 2.0
"""How long ``stop_tasks`` waits for cancelled tasks to finish their cleanup."""


class Core:
    """Implements ``kelpye.interfaces.ui.client.Core``."""

    def __init__(self, *, config_dir: Path | None, state_dir: Path | None = None,
                 exit_with_last_client: bool = False) -> None:
        self.config_dir = config_dir
        self.state_dir = state_dir
        """Where Runtime state such as Workspace Trust is saved; None keeps it in memory."""
        self.exit_with_last_client = exit_with_last_client
        """Closing the last Client's window exits kelpye (``builtins.window-close``).
        Set by whoever serves the core (``kelpye-core serve --exit-with-last-client``)."""
        self.exit_requested = asyncio.Event()
        """Set by ``request_exit``; whoever serves the core closes it then."""
        self.socket: Path | None = None
        """Where the core is served (``ui.client.serve``), for the MCP Bridge a launched agent is given."""
        self.owner = Owner("core", layer="default")
        """Owns the core's own Commands (``builtins``)."""
        self.disk = self.owner.child("disk")
        """The actor of Edit Groups that take in a changed file (``Buffers.sync``)."""
        self._tasks: dict[asyncio.Task[Any], Owner | None] = {}
        """Every running task, with the owner it was spawned for."""
        self._drain_pending = False
        self.closed = False
        """Set once ``close`` starts: teardown doesn't choose Buffer Types again."""

        self.codec = Utf8Codec()
        self.new_storage: Callable[..., TextStorage] = RopeStorage
        """Called as ``new_storage(text=...)``."""
        self.new_history: Callable[[], Any] = TreeHistory
        self.scopes = ScopeTargets(lambda type: self.buffer_types.lineage(type), lambda type: self.view_types.lineage(type))
        self.settings = SettingsStore(self)
        self.tracer = OtelTracer(
            max_spans=lambda: self.settings.get(core_settings.PROFILE_MAX_SPANS),
            running_owner=actor_name,
            # Any Client's secret Prompt: the wire's spans aren't tied to one Client's input.
            suppressed=lambda: secret_input.get() or self.clients.secret_active(),
        )
        self.bus = QueuedEventBus(
            max_depth=core_settings.EVENTS_MAX_DEPTH.default,
            max_failures=core_settings.EVENTS_MAX_FAILURES.default,
            log_size=EVENT_LOG_SIZE,
            path_of=self.scopes.path_of,
            tracer=self.tracer,
            run_as=run_as,
            spawn=self._spawn_callback,
            on_dropped=self._dropped,
        )
        self.agents = AgentManager(self)
        self.agent_permissions = AgentPermissionsImpl(self)
        self.services = Services(self)
        self.providers = Providers(self)
        self.commands = CommandRegistry(self)
        self.keys = KeyRegistry(self)
        self.buffer_types = BufferTypesImpl(self)
        self.view_types = ViewTypesImpl(self)
        self.activities = ActivitiesImpl(self)
        self.buffers = Buffers(self)
        self.workspaces = WorkspacesImpl(self)
        self.hosts = HostManager(self)
        self.extensions = ExtensionManager(self)
        self.plugins = PluginManager(self)
        self.clients = ClientRegistry(self)
        self.notifications = Notifications(self)
        self.decorations = DecorationRegistry(self)
        self.embeds = EmbedRegistry(self)
        self.terminals = LiveTerminalsImpl(self)
        self.tunnels = TunnelManager(self)
        self.visits = Visits(self)
        self.frames = FrameBuilder(self)
        self.python = PythonShellImpl(self)
        """The Python Shell; IPython itself is created on first use."""
        self.agent_sessions = AgentSessionsImpl(self)
        self.requirements = RequirementsImpl(self)

        for setting in (*_core_settings(), *NOTIFICATION_SETTINGS):
            self.settings.declare(setting, None)
        self.buffer_types.install_core_values()
        builtins.register(self)
        workspace_commands.register(self)
        requirements.register(self)

    # --- the user Plugin -------------------------------------------------------

    @property
    def user(self) -> Owner:
        return self.plugins.user

    # --- choke points ------------------------------------------------------------

    def publish(
        self,
        event: Event | Callable[[EventId], Event],
        *,
        source: str | None = None,
        cause: EventId | None = None,
    ) -> EventId | None:
        """Queue an Event. ``source`` defaults to the actor. While a secret
        prompt's input is handled, only ``PromptChanged`` is published.
        """
        if secret_input.get() and not (isinstance(event, PromptChanged)):
            return None
        id = self.bus.publish(event, source=source if source is not None else actor_name(), cause=cause)
        if self.agents.sessions:
            self.agents.published(id)
        self.invalidate()
        return id

    def spawn(self, coro: Awaitable[Any], *, owner: Owner | None, name: str) -> asyncio.Task[Any]:
        """Start ``coro`` as ``owner``'s task, in a copy of the current
        context. It is cancelled when the owner goes away and awaited by
        ``close``; a failure is logged against the owner. The actor at the
        time of the call stays the task's actor, so work started inside
        ``acting()`` or a command run is still attributed to whoever asked.
        """
        who = actor()

        async def body() -> Any:
            with command_body(owner, who):
                return await coro

        task = asyncio.get_running_loop().create_task(body(), name=name)
        self._track_task(task, owner)
        if inspect.iscoroutine(coro):
            # Cancelled before it started: close it, so it isn't reported as never awaited.
            task.add_done_callback(lambda _: coro.close() if inspect.getcoroutinestate(coro) == "CORO_CREATED" else None)
        return task

    def spawn_detached(self, coro: Coroutine[Any, Any, Any], *, name: str) -> asyncio.Task[Any]:
        """A long-lived core task (input loop, Frame task, watchers). It runs
        in a fresh context, so it never inherits an actor, a cause or a span.
        """
        task = asyncio.get_running_loop().create_task(coro, name=name, context=contextvars.Context())
        self._track_task(task, None)
        return task

    def _track_task(self, task: asyncio.Task[Any], owner: Owner | None) -> None:
        self._tasks[task] = owner
        untrack = owner.track(task.cancel) if owner is not None else None
        owner_name = owner.name if owner is not None else "core"

        def done(t: asyncio.Task[Any]) -> None:
            self._tasks.pop(t, None)
            if untrack is not None:
                untrack()
            if not t.cancelled() and t.exception() is not None:
                log.warning("task %r of %s failed", t.get_name(), owner_name, exc_info=t.exception())

        task.add_done_callback(done)

    async def stop_tasks(self, owners: Sequence[Owner] | None = None) -> None:
        """Cancel the tasks of ``owners`` and their descendants (None:
        every task), and wait up to ``TASK_GRACE`` seconds for them, and
        any their cleanup starts, to end. Unloading a Plugin waits for this
        first, so cleanup still sees what the Plugin declared. A task still
        running after that is logged and left behind."""
        loop = asyncio.get_running_loop()
        grace = TASK_GRACE
        deadline = loop.time() + grace
        me = asyncio.current_task()

        def mine(owner: Owner | None) -> bool:
            return owners is None or (owner is not None and any(owner.within(w) for w in owners))

        while tasks := [t for t, o in self._tasks.items() if t is not me and not t.done() and mine(o)]:
            for t in tasks:
                t.cancel()
            _, pending = await asyncio.wait(tasks, timeout=max(deadline - loop.time(), 0))
            if pending:
                log.warning("tasks still running %.1fs after they were cancelled: %s", grace,
                            ", ".join(sorted(t.get_name() for t in pending)))
                return

    def _spawn_callback(self, owner: Owner, coro: Coroutine[Any, Any, None]) -> asyncio.Task[Any]:
        # Called by the bus inside the delivery, so the task inherits the
        # delivery's cause and span; ``spawn`` re-enters ``run_as(owner)``.
        return self.spawn(coro, owner=owner, name=f"event callback of {owner}")

    def _dropped(self, owner: Owner, failures: int) -> None:
        self.notifications.notify(
            self.owner, f"{owner}: event callbacks failed {failures} times in a row and were unsubscribed", Level.ERROR)

    def invalidate(self) -> None:
        """Schedule a new Frame for every Client. With none attached there
        are no Frames, so the event queue is drained soon instead: a headless
        core (agents, tests, a server between Clients) still delivers Events."""
        if self.clients.invalidate() or self._drain_pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._drain_pending = True
        loop.call_soon(self._drain_headless)

    def _drain_headless(self) -> None:
        self._drain_pending = False
        self.spawn_detached(self.bus.drain(), name="event drain")

    def request_exit(self, reason: str) -> None:
        """Detach every Client with ``Exit(reason)`` and set ``exit_requested``."""
        for client in self.clients.all():
            client.context.detach(reason)
        self.exit_requested.set()

    # --- ui.client.Core ------------------------------------------------------------

    async def attach(self, hello: Hello) -> Session:
        if hello.protocol_version != PROTOCOL_VERSION:
            raise ProtocolMismatch(f"protocol {hello.protocol_version} isn't {PROTOCOL_VERSION}")
        if EmbedKind.TERMINAL in hello.embeds:
            raise ValueError("a Client can't draw Terminal Embeds: the core draws them")
        if self.closed:
            raise RuntimeError("the core is closed")
        return await self.clients.attach(hello)

    async def attach_agent(self, hello: AgentHello, *, peer: Peer | None = None) -> SessionChannel:
        if hello.protocol_version != PROTOCOL_VERSION:
            raise ProtocolMismatch(f"protocol {hello.protocol_version} isn't {PROTOCOL_VERSION}")
        if self.closed:
            raise AgentRefused("the core is closed")
        if hello.token is not None:  # a launched agent's bridge: never falls back to asking
            return await self.agents.bind(hello.token, peer)
        return await self.agents.attach(hello, peer)

    async def visit(self, request: Visit, *, peer: Peer | None = None) -> VisitingImpl:
        if request.protocol_version != PROTOCOL_VERSION:
            raise ProtocolMismatch(f"protocol {request.protocol_version} isn't {PROTOCOL_VERSION}")
        if self.closed:
            raise RuntimeError("the core is closed")
        await self.plugins.idle.wait()  # a Reload finishes first
        return await self.visits.visit(request, peer)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.visits.close()
        await self.clients.close_all()
        await self.agent_sessions.shutdown()
        self.agents.close_all()
        await self.plugins.close()
        await self.terminals.close()
        await self.stop_tasks()
        await self.tunnels.close()
        await self.hosts.close()
        self.python.close()


def _core_settings() -> list[Any]:
    from kelpye.interfaces.config.settings import Setting

    found: list[Any] = []
    for v in vars(core_settings).values():
        group = v if isinstance(v, tuple) else (v,)  # e.g. FACE_TERMINAL_ANSI
        found += [s for s in group if isinstance(s, Setting)]
    return found


async def start_core(
    *,
    config_dir: Path | None,
    state_dir: Path | None = None,
    init: Callable[[UserApi], None | Awaitable[None]] | None = None,
    exit_with_last_client: bool = False,
) -> Core:
    """See ``kelpye.interfaces.ui.client.start_core``. ``exit_with_last_client``
    is for whoever serves the core (``Core.exit_with_last_client``).
    """
    core = Core(config_dir=config_dir, state_dir=state_dir, exit_with_last_client=exit_with_last_client)
    core.workspaces.load()
    await core.plugins.run_init(init, config_dir)
    await core.bus.drain()
    return core
