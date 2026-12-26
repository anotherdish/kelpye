"""Registrar facades: what Plugins, Extensions and sub-owners hold (WP1,
runtime kernel).

A facade keeps only the core, its owner and its Scope. Ownership of what a
call creates comes from the running owner (``owners``), not from which
facade was called; the facade's own owner matters for registrations.
"""

from __future__ import annotations

import builtins
import inspect
import re
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.faces import FacesImpl
from kelpye.implementations.core.implementations.trace.otel import check_attr
from kelpye.implementations.core.keys import EachKeymap
from kelpye.implementations.core.notifications import NotificationsView
from kelpye.implementations.core.owners import Owner, acting, actor, check_configuration_write, command_body
from kelpye.implementations.core.scopes import refuse_view_types
from kelpye.interfaces.config.scope import AnyOf, At, Provenance, Scope, ScopePath, alternatives, directory
from kelpye.interfaces.config.settings import Setting, Settings, SettingValues
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime import agent as _agent
from kelpye.interfaces.runtime import events as _events
from kelpye.interfaces.runtime import python as _python
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.command import ClientContext, Commands, Middleware, SaveTransform
from kelpye.interfaces.runtime.events import Callback, Event, EventId, EventRecord, Subscription
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, ScopeTarget
from kelpye.interfaces.runtime.plugin import KeyConflict, Patch, Plugin
from kelpye.interfaces.runtime.provider import Asking, BufferRequest, Handler, ProviderInfo, ProviderRef, Request
from kelpye.interfaces.runtime.requirement import Requirements
from kelpye.interfaces.runtime.service import interface_name
from kelpye.interfaces.runtime.trace import Cost, Span, SpanId, SpanRecord, SpanValue
from kelpye.interfaces.text.buffer import Buffer, Buffers
from kelpye.interfaces.text.buffer_type import BufferType, BufferTypes
from kelpye.interfaces.ui.decoration import DecorationLayer, ViewDecorator
from kelpye.interfaces.ui.embed import EmbedInstance, EmbedSnapshot
from kelpye.interfaces.ui.keymap import KeyBindGroup, Keymap, KeyResolver
from kelpye.interfaces.ui.view import View, ViewId
from kelpye.interfaces.ui.view_type import ViewType, ViewTypes

if TYPE_CHECKING:
    from pathlib import Path

    from kelpye.implementations.core.activities import ActivitiesImpl, ActivityRunImpl
    from kelpye.implementations.core.agent_permissions import AgentPermissionsImpl
    from kelpye.implementations.core.core import Core
    from kelpye.interfaces.hosts.host import Host, HostFactory
    from kelpye.interfaces.hosts.location import HostId
    from kelpye.interfaces.hosts.workspace import Workspaces
    from kelpye.interfaces.runtime.agent_sessions import AgentSessions, McpOffer
    from kelpye.interfaces.runtime.python import PythonShell
    from kelpye.interfaces.runtime.terminal import LiveTerminals
    from kelpye.interfaces.ui.faces import Faces

_FAMILY_BASES = (Event, _events.BufferEvent, _events.ViewEvent, _events.HostEvent)
CORE_FACTS: tuple[type[Event], ...] = tuple(
    cls
    for module in (_events, _agent, _python)
    for cls in vars(module).values()
    if isinstance(cls, type)
    and issubclass(cls, Event)
    and cls.__module__ == module.__name__
    and cls not in _FAMILY_BASES
)
"""Event classes only the core publishes (``Registrar.emit``)."""

_PLUGIN_SPAN = re.compile(r"[a-z0-9.-]{1,64}")
"""``Registrar.span``'s names; the core's own may also hold ``_``."""


def check_emittable(event: Event) -> None:
    if not isinstance(event, Event):
        raise TypeError(f"not an Event: {type(event).__name__}")
    if isinstance(event, CORE_FACTS):
        raise TypeError(f"{type(event).__qualname__} is a core fact and can't be emitted by a Plugin")


class RegistrarImpl:
    """``Registrar`` for ``owner`` at ``scope``."""

    def __init__(self, core: Core, owner: Owner, scope: Scope | AnyOf) -> None:
        self._core = core
        self._owner = owner
        self._scope = scope

    @property
    def owner(self) -> str:
        return self._owner.name

    @property
    def scopes(self) -> tuple[Scope, ...]:
        return self._core.scopes.open_alternatives(self._scope)

    @property
    def keymap(self) -> Keymap:
        return self._keymap(None)

    def _keymap(self, group: KeyBindGroup | None) -> Keymap:
        maps = [self._core.keys.keymap(self._owner, s, group) for s in self.scopes]
        return maps[0] if len(maps) == 1 else EachKeymap(maps)

    def in_group(self, group: KeyBindGroup) -> Keymap:
        if not isinstance(group, KeyBindGroup):
            raise TypeError(f"in_group takes a KeyBindGroup, not {type(group).__name__}")
        return self._keymap(group)

    @property
    def settings(self) -> Settings:
        return self._core.settings

    @property
    def values(self) -> SettingValues:
        return self._core.settings.values_for(self._owner, *self.scopes)

    @property
    def notifications(self) -> NotificationsView:
        return NotificationsView(self._core, self._owner)

    def subscribe[E: Event](self, type: type[E], callback: Callback[E]) -> Subscription:
        if not (isinstance(type, builtins.type) and issubclass(type, Event)):
            raise TypeError("subscribe needs an Event class")
        sub = self._core.bus.subscribe(type, callback, owner=self._owner, within=self._scope)
        untrack = self._core.scopes.own(self._owner, self._scope, sub.cancel)
        return _Subscription(sub, untrack)

    def emit(self, event: Event) -> None:
        check_emittable(event)
        self._core.publish(event)

    def decoration_layer(
        self, buffer: Buffer, name: str, *, view: View | None = None, priority: int = 0
    ) -> DecorationLayer:
        return self._core.decorations.layer(self._owner, buffer, name, view=view, priority=priority)  # type: ignore[arg-type]

    def view_decorator(self, fn: ViewDecorator, *, priority: int = 0) -> None:
        self._core.decorations.add_view_decorator(self._owner, self._scope, fn, priority)

    def embed(self, content: Any, handler: Any = None) -> Any:
        return self._core.embeds.create(self._owner, content, handler)

    def provide[T](self, interface: type[T], impl: T) -> None:
        if not (isinstance(interface, type) and inspect.isabstract(interface)):
            raise TypeError(f"provide needs an abstract class (an ABC with abstract methods), not {interface!r}")
        if not isinstance(impl, interface):
            raise TypeError(f"{impl!r} isn't a {interface_name(interface)}")
        for scope in self.scopes:
            refuse_view_types(scope, "a Service")
        for scope in self.scopes:
            self._core.services.provide(interface, impl, self._owner, scope)

    def service[T](self, interface: type[T], at: At = None) -> T:
        _check_class(interface)
        return self._core.services.get(interface, self._core.scopes.path_of(at))  # type: ignore[no-any-return]

    def provenance(self, interface: type[Any], at: At = None) -> Provenance | None:
        _check_class(interface)
        return self._core.services.provenance(interface, self._core.scopes.path_of(at))

    def add_provider(self, name: str, *handlers: Handler[Any]) -> ProviderRef:
        if len(self.scopes) > 1:
            raise ValueError("a Provider is registered at one Scope: add one at each alternative")
        return self._core.providers.add(self._owner, self.scopes[0], name, handlers)

    def ask[R](self, request: Request[R], *, at: At = None, timeout: float | None = None) -> Asking[R]:
        return self._core.providers.ask(request, self._request_path(request, at), timeout)

    async def ask_one[R](
        self, provider: ProviderRef, request: Request[R], *, timeout: float | None = None
    ) -> R | None:
        return await self._core.providers.ask_one(provider, request, self._request_path(request, None), timeout)

    def describe_providers(self, request: type[Request[Any]], at: At = None) -> Sequence[ProviderInfo]:
        if not (isinstance(request, type) and issubclass(request, Request)):
            raise TypeError(f"describe_providers takes a Request type, not {request!r:.60}")
        return self._core.providers.describe(request, self._core.scopes.provider_path(at))

    def _request_path(self, request: Request[Any], at: At) -> ScopePath:
        if not isinstance(request, Request):
            raise TypeError(f"expected a Request, not {type(request).__name__}")
        if at is None and isinstance(request, BufferRequest):
            at = request.buffer
        return self._core.scopes.provider_path(at)

    def request_types(self, name: str | None = None) -> Sequence[type[Request[Any]]]:
        return self._core.providers.request_types(name)

    def in_scope(self, target: View | Buffer | Location | Scope | AnyOf) -> RegistrarImpl:
        # A type or Activity needn't be registered or running: what is contributed there waits.
        scope = (directory(target.host, target.path) if isinstance(target, Location)
                 else target if isinstance(target, (Scope, AnyOf)) else getattr(target, "scope", None))
        if not isinstance(scope, (Scope, AnyOf)):
            raise TypeError(f"in_scope takes a View, Buffer, Location or Scope, not {type(target).__name__}")
        for s in alternatives(scope):
            if not self._core.scopes.is_open(s):
                raise ValueError(f"{s} isn't open")
        return RegistrarImpl(self._core, self._owner, scope)

    def span(self, name: str, **attrs: SpanValue) -> AbstractContextManager[Span]:
        if not isinstance(name, str) or not _PLUGIN_SPAN.fullmatch(name):
            raise ValueError(f"bad span name {name!r}: expected [a-z0-9.-], at most 64 characters")
        for key, value in attrs.items():
            check_attr(key, value)
        return self._core.tracer.span(name, owner=self._owner.name, event=None, **attrs)

    def as_owner(self) -> AbstractContextManager[None]:
        return command_body(self._owner, actor())

    def spawn_task(self, coro: Awaitable[Any], *, name: str) -> None:
        self._core.spawn(coro, owner=self._owner, name=name)

    def attach(self, cls: type[Extension], target: Any) -> Any:
        return self._core.extensions.attach(cls, target, self._owner)

    def child(self, name: str, *, label: str | None = None, agent_session: bool = False) -> ChildRegistrarImpl:
        return ChildRegistrarImpl(self._core, self._owner.child(name, label, agent_session=agent_session), self._scope)


class ChildRegistrarImpl(RegistrarImpl):
    def acting(self) -> AbstractContextManager[None]:
        return acting(self._owner)

    def close(self) -> None:
        self._owner.close()


class _Withdrawal:
    __slots__ = ("cancel",)

    def __init__(self, cancel: Callable[[], None]) -> None:
        self.cancel = cancel


class _Subscription:
    __slots__ = ("_sub", "_untrack")

    def __init__(self, sub: Subscription, untrack: Callable[[], None]) -> None:
        self._sub = sub
        self._untrack = untrack

    def cancel(self) -> None:
        self._sub.cancel()
        self._untrack()


class EventLogView:
    """``PluginApi.events``: reading only. Publishing goes through ``emit``."""

    def __init__(self, core: Core) -> None:
        self._core = core

    def recent(self, limit: int = 200) -> Sequence[EventRecord[Event]]:
        return self._core.bus.recent(limit)

    def get(self, id: EventId) -> EventRecord[Event] | None:
        return self._core.bus.get(id)


class ProfileView:
    """``PluginApi.profile``: control and questions, never exporters."""

    def __init__(self, core: Core) -> None:
        self._core = core

    @property
    def recording(self) -> bool:
        return self._core.tracer.recording

    def start(self) -> None:
        self._core.tracer.start()

    def stop(self) -> None:
        self._core.tracer.stop()

    def costs(self) -> Sequence[Cost]:
        return self._core.tracer.costs()

    def turns(self, limit: int = 50) -> Sequence[SpanRecord]:
        return self._core.tracer.turns(limit)

    def tree(self, root: SpanId) -> Sequence[SpanRecord]:
        return self._core.tracer.tree(root)

    def for_event(self, id: EventId) -> Sequence[SpanRecord]:
        return self._core.tracer.for_event(id)


class PluginApiImpl(RegistrarImpl):
    """``PluginApi`` at GLOBAL Scope. Service properties read ``core.<attr>``
    on every access, so replacing one takes effect at once.
    """

    def register_command(self, fn: Callable[..., Any]) -> None:
        self._core.commands.register(fn, self._owner)

    def preset(self, name: str, *, label: str | None = None) -> ChildRegistrarImpl:
        return ChildRegistrarImpl(self._core, self._owner.child(name, label, preset=True), self._scope)

    def declare_setting(self, setting: Setting[Any]) -> None:
        self._core.settings.declare(setting, self._owner)

    def present_notifications(self) -> Subscription:
        return self._core.notifications.present(self._owner)

    def register_extension(self, cls: type[Extension]) -> None:
        self._core.extensions.register(cls, self._owner)

    def add_rule(self, rule: ActivationRule) -> None:
        self._core.extensions.add_rule(rule, self._owner)

    def register_buffer_type(self, type: BufferType) -> None:
        self._core.buffer_types.register(type, self._owner)

    def buffer_type_files(self, type: BufferType, *globs: str) -> None:
        self._core.buffer_types.add_files(type, globs, self._owner)

    @property
    def buffer_types(self) -> BufferTypes:
        return self._core.buffer_types

    def register_view_type(self, type: ViewType) -> None:
        self._core.view_types.register(type, self._owner)

    @property
    def view_types(self) -> ViewTypes:
        return self._core.view_types

    def register_activity(self, activity: Activity) -> None:
        self._core.activities.register(activity, self._owner)

    def begin(self, activity: Activity) -> ActivityRunImpl:
        return self._core.activities.begin(activity, self._owner)

    @property
    def activities(self) -> ActivitiesImpl:
        return self._core.activities

    def keep(self, save: Callable[[], bytes]) -> bytes | None:
        return self._core.plugins.keep(self._owner, save)

    def add_middleware(self, middleware: Middleware) -> None:
        self._core.commands.add_middleware(middleware, self._owner)

    def add_save_transform(self, fn: SaveTransform, *, order: int = 0) -> None:
        self._core.buffers.add_save_transform(fn, order, self._owner)

    def provide_hosts(self, type: str, factory: HostFactory) -> None:
        self._core.hosts.provide(type, factory, self._owner)

    @property
    def commands(self) -> Commands:
        return self._core.commands

    @property
    def buffers(self) -> Buffers:
        return self._core.buffers

    @property
    def workspaces(self) -> Workspaces:
        return self._core.workspaces

    @property
    def events(self) -> EventLogView:
        return EventLogView(self._core)

    @property
    def keys(self) -> KeyResolver:
        return self._core.keys

    @property
    def faces(self) -> Faces:
        return FacesImpl(self._core)

    @property
    def config_dir(self) -> Path | None:
        return self._core.config_dir

    @property
    def profile(self) -> ProfileView:
        return ProfileView(self._core)

    def active_client(self) -> ClientContext | None:
        client = self._core.clients.active()
        return client.context if client is not None else None

    def clients(self) -> Sequence[ClientContext]:
        return [c.context for c in self._core.clients.in_attach_order()]

    @property
    def agent_permissions(self) -> AgentPermissionsImpl:
        return self._core.agent_permissions

    def grant(self, session: str, permission: str) -> None:
        self._core.agent_permissions.grant(session, permission)

    def revoke(self, session: str, permission: str) -> None:
        self._core.agent_permissions.revoke(session, permission)

    @property
    def python(self) -> PythonShell:
        return self._core.python

    @property
    def agent_sessions(self) -> AgentSessions:
        return self._core.agent_sessions

    def offer_mcp_server(self, offer: McpOffer) -> Subscription:
        check_configuration_write("offer MCP servers")
        withdraw = self._core.agent_sessions.offer(offer)
        return _Subscription(_Withdrawal(withdraw), self._core.scopes.own(self._owner, self._scope, withdraw))

    @property
    def terminals(self) -> LiveTerminals:
        return self._core.terminals

    @property
    def requirements(self) -> Requirements:
        return self._core.requirements

    async def read_embed(self, instance: EmbedInstance) -> EmbedSnapshot:
        return await self._core.embeds.snapshot(instance)

    def view(self, id: ViewId) -> View | None:
        return self._core.clients.view(id)

    def visit_waiting(self, buffer: Buffer) -> bool:
        return self._core.visits.waiting(buffer)

    def client_for(self, view: View) -> ClientContext | None:
        client = self._core.clients.client_of(view.id)
        return client.context if client is not None else None

    def extensions(self, at: ScopeTarget) -> Sequence[tuple[str, Scope, Provenance]]:
        return self._core.extensions.attached(at)

    def extension_types(self, base: type[Any]) -> Sequence[type[Any]]:
        return self._core.extensions.types(base)

    async def host(self, id: HostId) -> Host:
        return await self._core.hosts.get(id)


class UserApiImpl(PluginApiImpl):
    """``UserApi``: the ``user`` Plugin, ``init.py``."""

    def enable(self, plugin: type[Plugin], **config: Any) -> None:
        self._core.plugins.enable(plugin, config, self._owner)

    def disable(self, plugin: type[Plugin]) -> None:
        self._core.plugins.disable(plugin)

    def bind_keys(self, *plugins: type[Plugin]) -> Sequence[KeyConflict]:
        return self._core.plugins.bind_keys(plugins, self._owner)

    def configure(self, extension: type[Extension], **fields: Any) -> None:
        from kelpye.implementations.core.settings import validate

        settings = self._core.extensions.config_settings(extension, list(fields))
        checked = [validate(s, v) for s, v in zip(settings, fields.values())]  # all or nothing
        values = self._core.settings.values_for(self._owner, *self.scopes)
        for setting, value in zip(settings, checked):
            values.set(setting, value)

    @property
    def core(self) -> Any:
        return self._core

    def patch(self, obj: Any, attr: str, wrapper: Callable[[Any], Any]) -> None:
        self._core.plugins.patch(obj, attr, wrapper)

    def patches(self) -> Sequence[Patch]:
        return self._core.plugins.patches()


def _check_class(interface: object) -> None:
    if not isinstance(interface, type):
        raise TypeError(f"a service is looked up by its interface class, not {interface!r}")
