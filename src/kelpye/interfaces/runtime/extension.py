"""Extensions, Activation Rules and the Registrar shared by Plugins and
Extensions.

Everything registered through a Registrar (Subscriptions, Keymaps, Setting
values, Decoration Layers and decorators, Services, Providers, tasks,
children) is owned by that Registrar's owner and removed when the owner is
unloaded or detached. Owners never write cleanup code.

Ownership also covers things made through other interfaces. The core tracks
the *running owner*, whose code is running (command functions, Event
callbacks, Embed handlers, spawned tasks, ``Extension.attach``,
``Plugin.activate``), and records it on every Buffer created, View opened
in the tree or floating, Embed, Transient Keymap and Tunnel. They are closed
with the rest when the owner goes away; a View that is the last one in the
tree switches to another Buffer instead. A function called directly,
including a Service method, runs as its caller's owner. A command function
runs as the Plugin that registered it (see ``Commands.run``).

Owner and actor. The *actor* of a call is the innermost
``ChildRegistrar.acting`` child, or, inside a command function, the run's
source; otherwise it is the running owner. The actor is the ``source`` of
Events and Command runs and owns Spans.

The same tracking times that code: while profiling is on, each of those
calls is a span attributed to its owner (see ``runtime/trace.py``).
"""

from __future__ import annotations

import fnmatch
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, overload

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.decoration import DecorationLayer, ViewDecorator
from kelpye.interfaces.ui.embed import (
    Browser,
    BrowserEmbed,
    BrowserHandler,
    Embed,
    EmbedHandler,
    Image,
    Page,
    PageEmbed,
    PageHandler,
    Screencast,
    ScreencastEmbed,
    ScreencastHandler,
    Terminal,
    TerminalEmbed,
    TerminalHandler,
)
from kelpye.interfaces.runtime.events import Callback, Event, Subscription
from kelpye.interfaces.runtime.provider import Asking, Handler, ProviderInfo, ProviderRef, Request
from kelpye.interfaces.runtime.trace import Span, SpanValue
from kelpye.interfaces.ui.keymap import KeyBindGroup, Keymap
from kelpye.interfaces.ui.notification import Notifications
from kelpye.interfaces.config.scope import AnyOf, At, BufferScope, Provenance, Scope, ViewScope
from kelpye.interfaces.config.settings import ReadAt, Settings, SettingValues
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.ui.view import View

if TYPE_CHECKING:  # activity.py imports this module
    pass


class Registrar(Protocol):
    """A handle for contributing at a Scope, or at each of an ``AnyOf``'s
    Scopes, with automatic cleanup."""

    @property
    def owner(self) -> str: ...

    @property
    def scopes(self) -> tuple[Scope, ...]:
        """Where it contributes: one Scope, or each alternative of an
        ``AnyOf``. The members below call that ``scope``."""
        ...

    @property
    def keymap(self) -> Keymap:
        """This owner's Keymap at ``scope``."""
        ...

    def in_group(self, group: KeyBindGroup) -> Keymap:
        """This owner's Keymap for ``group`` at ``scope``,
        reached wherever the group is placed, e.g.
        ``api.in_scope(PYTHON).in_group(LOCAL)`` for ``SPC m`` in Python Buffers.
        Looks it up and places nothing; ``Keymap.group`` places.
        Raises TypeError unless ``group`` is a ``KeyBindGroup``.
        """
        ...

    @property
    def settings(self) -> Settings: ...

    @property
    def values(self) -> SettingValues:
        """Write Setting values at ``scope``."""
        ...

    @property
    def notifications(self) -> Notifications:
        """Raise, read and acknowledge notifications as this owner (``ui/notification.py``)."""
        ...

    def subscribe[E: Event](self, type: type[E], callback: Callback[E]) -> Subscription:
        """Subscribe to Events on whose path (``Event.scope``) ``scope``
        holds. At GLOBAL, that means every Event. At an ``AnyOf`` the
        callback runs once for an Event, however many alternatives hold.
        """
        ...

    def emit(self, event: Event) -> None:
        """Queue an Event whose ``source`` is the actor (see the module
        docstring). ``cause`` comes from what is being handled (see
        runtime/events.py).

        Raises TypeError for an instance of a concrete core Event class in
        ``runtime/events.py`` or ``runtime/agent.py``, or a subclass of one, so a Plugin can't forge
        core facts such as ``BufferSaved``. Plugins subclass ``Event`` or a
        family base (``BufferEvent``, ``ViewEvent``, ``HostEvent``).
        """
        ...

    def decoration_layer(
        self, buffer: Buffer, name: str, *, view: View | None = None, priority: int = 0
    ) -> DecorationLayer:
        """Get or create this owner's layer on ``buffer``. If ``view`` is
        given, the layer is drawn only in that View.
        """
        ...

    def view_decorator(self, fn: ViewDecorator, *, priority: int = 0) -> None:
        """Call ``fn`` for the visible lines of every View on whose path
        ``scope`` holds, once, each time a Frame is built (see
        ``ViewDecorator``). An exception from ``fn`` is handled like one
        from an Event callback: logged against the owner, and the owner is
        dropped after ``events.max_failures`` in a row.
        """
        ...

    @overload
    def embed(self, content: Image, handler: EmbedHandler | None = None) -> Embed[Image]: ...
    @overload
    def embed(self, content: Page, handler: PageHandler | None = None) -> PageEmbed: ...
    @overload
    def embed(self, content: Screencast, handler: ScreencastHandler | None = None) -> ScreencastEmbed: ...
    @overload
    def embed(self, content: Terminal, handler: TerminalHandler | None = None) -> TerminalEmbed: ...
    @overload
    def embed(self, content: Browser, handler: BrowserHandler | None = None) -> BrowserEmbed:
        """Create an Embed owned by this owner (see ui/embed.py). It shows
        nothing until it is placed with ``View.set_embed`` or a
        ``decoration.EmbedBlock``.

        Raises ValueError for the reasons the content's type gives, or if
        this owner's Embeds together would exceed
        ``embed.MAX_OWNER_EMBED_BYTES``.
        """
        ...

    def provide[T](self, interface: type[T], impl: T) -> None:
        """Offer ``impl`` as the Service ``interface`` at ``scope``. An
        Extension attached to a Buffer serves that Buffer; a Plugin at GLOBAL
        Scope serves everything without a closer provider.

        ``interface`` is an abstract class (an ABC with abstract methods),
        the contract consumers look up; any owner may provide it. Lookup
        matches that exact class, never a subclass, so a provider filling
        two contracts calls ``provide`` once for each. Define interfaces
        in importable modules, not ``init.py``: reloading ``init.py``
        makes a new class that no longer matches the old one.

        At one Scope the newest provider wins, and when it goes away the
        one it replaced is back (the same rule as commands).

        Raises TypeError if ``interface`` isn't an abstract class or
        ``impl`` isn't an instance of it, and ValueError at a View Type:
        what a caller holds would change under it with a key press.
        """
        ...

    def service[T](self, interface: type[T], at: At = None) -> T:
        """The provider of ``interface`` closest along ``at``'s Scope path
        (see ``At``; None is GLOBAL alone, whatever this Registrar's Scope).
        An Extension passes the target it got in ``attach``. Raises
        ServiceUnavailable if there is none, and TypeError if ``interface``
        isn't a class.

        Look it up each time it is used, not once in ``activate``: the
        provider may not be loaded yet, and an object kept after its
        provider unloads is stale. A Plugin that can't work without a
        provider names that Plugin in ``Plugin.requires``.

        Type checking: pyright accepts an abstract class here; mypy reports
        ``type-abstract`` unless that error code is disabled.

        A call on the result is a plain call, so it runs as the caller's
        owner: ownership, ``source`` and Cause stay the caller's. It doesn't
        pass through Command Middleware.
        """
        ...

    def provenance(self, interface: type[Any], at: At = None) -> Provenance | None:
        """Who ``service`` would return right now, for describe commands
        and provenance views.
        """
        ...

    def add_provider(self, name: str, *handlers: Handler[Any]) -> ProviderRef:
        """Answer Requests at ``scope`` as the Provider ``name``, one
        Handler per Request type (see ``runtime/provider.py``). Withdrawn
        when this owner, Extension or Scope goes away; ``ProvidersChanged``
        is published on add and withdraw. Registering the same ``name`` at
        the same Scope again shadows the older Provider until it goes.

        Raises ValueError for a name that isn't a ``trace.LABEL``, no
        handlers, one Request type twice, or a View Type or ``AnyOf`` as
        ``scope``; TypeError for a Request type
        that isn't a frozen dataclass with a ``name``.
        """
        ...

    def ask[R](self, request: Request[R], *, at: At = None, timeout: float | None = None) -> Asking[R]:
        """Ask every Provider along ``at``'s Scope path that answers exactly
        ``type(request)``, starting all handlers now. ``at`` None means
        ``request.buffer`` for a ``BufferRequest``, else GLOBAL. A View's or
        Buffer's path has its effective Workspace's ``via`` directories
        after its own (``WorkspaceBinding``), so tooling at the root of the
        Workspace serving it answers.

        Rank follows the Settings stack (narrower Scope, higher Layer,
        later-enabled Plugin), not registration time, then ``providers.order``
        moves the Providers it names first, in its order. Not asked: those
        ``providers.disabled`` matches, those shadowed by a closer Provider
        with the same name, and labelled owners' Providers for a Request
        with ``labelled_providers`` False, or an ``edits`` one unless
        ``providers.labelled_edits``.

        A handler runs as its Provider's owner with the asker as actor (as a
        command function does), in a ``provider.answer`` span with
        ``provider`` and ``request`` attributes. An exception, a timeout
        (``timeout``, else ``providers.timeout``) or a ``BufferRequest``
        whose Buffer changed gives no Answer and is logged against the
        Provider's owner; ``Asking.misses`` says which and why.
        """
        ...

    async def ask_one[R](
        self, provider: ProviderRef, request: Request[R], *, timeout: float | None = None
    ) -> R | None:
        """Ask only ``provider``, under ``ask``'s disabled, labelled,
        timeout and staleness rules (an excluded Provider answers None).
        Raises ProviderGone if it was withdrawn and TypeError if it doesn't
        answer ``type(request)``.
        """
        ...

    def describe_providers(self, request: type[Request[Any]], at: At = None) -> Sequence[ProviderInfo]:
        """Every Provider of ``request`` along ``at``'s path (with ``via``'s
        directories, as ``ask``), as ``ask`` would rank them, the excluded
        ones with why.
        """
        ...

    def request_types(self, name: str | None = None) -> Sequence[type[Request[Any]]]:
        """The Request types some live Provider answers, anywhere; only
        those named ``name`` if given (a Reload may leave two).
        """
        ...

    def in_scope(self, target: View | Buffer | Location | Scope | AnyOf) -> Registrar:
        """A Registrar for the same owner at another Scope, wider or
        narrower, e.g. to give a popup View its own Keymap, or at a Buffer
        Type for every Buffer of that type. It isn't a Keymap: go on with
        ``.keymap``, ``.in_group(...)`` or
        ``.values``. A View or Buffer gives its own Scope, a Location the
        DIRECTORY Scope of that directory (``scope.directory``). A
        Scope itself is accepted too, and ``&`` and ``|`` combine them:
        ``api.in_scope(PYTHON & NORMAL)``. The new Scope replaces this
        Registrar's; it isn't added to it. What it registers goes away with the owner, or when the
        Scope's target closes. It keeps the owner's Owner Label.

        A Buffer Type or View Type needn't be registered yet: what is contributed at an
        unregistered type waits, applies once a Plugin registers it, and is
        listed meanwhile (``buffer-type-describe``), so config that names
        a disabled Plugin's type doesn't fail. A DIRECTORY Scope is always
        open, whether or not its Host is connected or the directory exists,
        so per-Host and per-directory values can be set ahead of time.
        An Activity's Scope is always open too: what is contributed there
        applies while a run of it is live (``runtime/activity.py``).
        Raises ValueError for a View or Buffer (or its Scope) that isn't
        open.
        """
        ...

    def span(self, name: str, **attrs: SpanValue) -> AbstractContextManager[Span]:
        """Time the enclosed work as a span owned by the actor (see the
        module docstring), under the current span.
        It may span ``await``s. Use it around work that may be expensive and
        that the core doesn't already time, such as one request to a server.

        ``name`` is ``[a-z0-9.-]+``, at most 64 characters, and starts with
        the Plugin's name by convention. Raises ValueError for a bad name or
        attribute key and TypeError for a value that isn't a ``SpanValue``
        (see ``Span.set``), whether or not profiling is on.
        """
        ...

    def as_owner(self) -> AbstractContextManager[None]:
        """Run the enclosed code as this owner's own, the current actor kept:
        for a Service's method, which otherwise runs as its caller's owner
        (``service``) and so can't edit this owner's read-only Buffers.
        """
        ...

    def spawn_task(self, coro: Awaitable[Any], *, name: str) -> None:
        """Start a task that is cancelled when the owner goes away. Its
        failures are logged against the owner. The actor at the time of
        the call (``ChildRegistrar.acting``, or a command run's source)
        stays the task's actor, so its Events keep that source.
        """
        ...

    def attach[E: Extension](self, cls: type[E], target: ScopeTarget) -> Attachment[E]:
        """Attach the registered Extension class ``cls`` to ``target`` now,
        without an Activation Rule, e.g. a picker's keys on a prompt View
        for as long as the picker is open.

        The instance is built and owned as one attached by a rule
        (``"{plugin}/{name}"``, Config resolved at ``target``), and
        provenance names this owner (``"attached by {owner}"``). It is
        detached by ``Attachment.close``, when this owner goes away, when
        the target closes, when the Plugin that registered ``cls`` unloads,
        or when ``{name}.enabled`` becomes False at the target. A Config
        change rebuilds it in place, so the Attachment stays valid. If
        ``Extension.attach`` raises, the failure is logged as usual and the
        Attachment is returned closed.

        Raises KeyError if ``cls`` isn't registered, and ValueError if the
        target isn't open, ``cls`` is already attached to it, or it is
        disabled there.
        """
        ...

    def child(self, name: str, *, label: str | None = None, agent_session: bool = False) -> ChildRegistrar:
        """A sub-owner named ``"{owner}:{name}"`` with its own lifetime, for
        work done on behalf of someone else, such as one Agent Session.
        Raises ValueError if the name is in use or isn't
        ``[a-z0-9-]+``; a name is free again once its child is closed.

        ``label`` is the child's Owner Label: ``label=None`` inherits the
        parent's, so a child of a labelled owner is always labelled. A
        child's Setting values and Keymaps are in its parent's Layer,
        except that the ``user`` Plugin's children are in ``"plugin"``: so a
        child of ``system`` or of a preset (``PluginApi.preset``) is
        ``"configured"``.

        A label is provenance, not a limit: a labelled owner has the same
        powers as any other owner. ``agent_session=True`` marks the child,
        and everything under it, as an Agent Session: any
        Configuration write whose actor it is, such as ``Keymap.bind``,
        raises ``ConfigurationRefused``, except the chrome of its own Views
        (``ui/chrome.py``). The core marks each Agent Session
        this way (``runtime/agent.py``).

        What a labelled owner puts on screen can't pass for the editor's own
        UI. Every View it opens, and every View showing one of its Buffers
        or Embeds, shows ``label`` in the ``owner-label`` face, which the
        core draws itself and outside the Embed: a title row on a Floating
        View, a label row on an ``EmbedBlock`` (see ``decoration.EmbedBlock``),
        or the start of the mode line on a tree View. The label is on screen
        whenever any part of what it labels is. When the actor is labelled,
        its notifications (``ui/notification.py``) and the prompt it asks with
        (``Prompt``) carry ``[label]`` in the same face.
        """
        ...


class ChildRegistrar(Registrar, Protocol):
    """A sub-owner (see ``Registrar.child``). It also goes away when its
    parent does.
    """

    def acting(self) -> AbstractContextManager[None]:
        """Run the enclosed code as this owner. Inside the block, and in
        tasks started inside it, everything created is owned by the child,
        and Events and Command runs have it as their ``source``.
        """
        ...

    def close(self) -> None:
        """Remove everything this owner registered or created, including
        its own children. Calling it twice does nothing.
        """
        ...


type ScopeTarget = View | Buffer
"""What an Extension attaches to: a View (VIEW rules) or a Buffer (BUFFER rules)."""


class Attachment[E: Extension](Protocol):
    """An Extension attached explicitly (``Registrar.attach``)."""

    @property
    def extension(self) -> E | None:
        """The live instance, or None once detached. A Config change
        replaces the instance, so read this each time instead of keeping it.
        """
        ...

    def close(self) -> None:
        """Detach the instance, removing its contributions. Calling it
        twice does nothing.
        """
        ...


class Extension(ABC):
    """A configurable bundle of behaviour, attached to one Scope.

    ``Config`` is a frozen dataclass. Registering the class declares each
    field as a Setting named ``"{name}.{field}"``, with the class's
    ``read_at``: ``"view"`` by default, since an instance's Config is
    resolved at its target's path. Narrow it for an Extension whose Config
    must not vary per View or Buffer. A field's ``metadata`` may give:

    - ``"workspace"``: its ``WorkspacePolicy`` (see ``Setting.workspace``).
    - ``"doc"``: the Setting's doc, shown by describe commands.
    - ``"validate"``: the Setting's ``validate``. Without it a field typed
      as a container is checked against its type hint, element by element:
      ``tuple[X, ...]`` accepts a list or tuple and gives a tuple,
      ``Mapping[K, V]`` gives a read-only mapping, so Config stays
      immutable, and a ``float`` accepts an int. Other fields are checked
      with ``isinstance``.

    The default (``default_factory`` for a container) is validated too, so
    a bad default raises ValueError at registration. Registering also
    declares ``"{name}.enabled"`` (default True, the class's ``read_at``),
    which a directory file whose Workspace is untrusted can only set to
    False.

    ``name`` matches ``[a-z0-9][a-z0-9-]*``; ``register_extension`` raises
    ValueError otherwise or if it is taken. An instance's owner is
    ``"{plugin}/{name}"``.

    The core builds at most one instance per (class, Scope target), passing
    the Config resolved at the target's Scope path, even when several rules
    match; provenance names the earliest-added matching rule, or the owner
    that attached it explicitly (``Registrar.attach``). When any of
    those resolved values changes, the instance is detached and rebuilt,
    with the ``SettingChanged`` as the cause. An instance can't set its own
    Config Settings (``SettingValues.set`` raises ValueError), since that
    would rebuild it.
    """

    name: ClassVar[str]
    Config: ClassVar[type]
    read_at: ClassVar[ReadAt] = "view"

    def __init__(self, config: Any) -> None:
        self.config = config

    @abstractmethod
    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        """Make the contributions. Must not block; start async work with
        ``registrar.spawn_task``. Cleanup on detach is automatic.

        If it raises, its contributions are removed, the failure is logged
        against the Plugin, and no ``ExtensionAttached`` is published.
        """


@dataclass(frozen=True, slots=True)
class ActivationRule:
    """Attach ``extension`` to every target of kind ``scope`` that satisfies ``when``.

    Rules are re-checked when targets appear or change, for example when a
    Buffer is opened or saved under a new Location, its effective Workspace
    changes (``Buffer.workspace_binding``), or a View shows another
    Buffer. A ``when`` that raises counts as False and is logged against
    the rule's Plugin.

    ``scope`` must be ``ViewScope`` or ``BufferScope``; anything else raises ValueError when
    constructed. To act per directory or Host, match Buffers by their
    ``directory``.
    """

    name: str
    extension: type[Extension]
    scope: type[ViewScope] | type[BufferScope]
    when: Callable[[ScopeTarget], bool]

    def __post_init__(self) -> None:
        if self.scope not in _RULE_SCOPES:
            raise ValueError(f"an ActivationRule can't target {self.scope!r}")

    @classmethod
    def files(cls, name: str, extension: type[Extension], *globs: str) -> ActivationRule:
        """Match BUFFER targets whose Location's file name matches any of
        ``globs``, e.g. ``"*.py"``.

        Each glob is matched against ``location.path.name`` with
        ``fnmatch.fnmatchcase``, so matching is case-sensitive and never
        looks at directories. A Buffer without a Location never matches.
        Raises ValueError if no globs are given or a glob contains ``/``.
        """
        if not globs or any("/" in glob for glob in globs):
            raise ValueError(f"need file-name globs without '/': {globs!r}")

        def when(target: ScopeTarget) -> bool:
            location = getattr(target, "location", None)
            return location is not None and any(
                fnmatch.fnmatchcase(location.path.name, glob) for glob in globs
            )

        return cls(name, extension, BufferScope, when)

    @classmethod
    def types(cls, name: str, extension: type[Extension], *types: BufferType) -> ActivationRule:
        """Match BUFFER targets whose type is any of ``types`` or descends
        from one (``BufferType.is_a``). Re-checked when a Buffer's type
        changes. Raises ValueError if no types are given.
        """
        if not types:
            raise ValueError("need at least one Buffer Type")

        def when(target: ScopeTarget) -> bool:
            buffer_type = getattr(target, "type", None)
            return isinstance(buffer_type, BufferType) and any(buffer_type.is_a(t) for t in types)

        return cls(name, extension, BufferScope, when)


_RULE_SCOPES = frozenset({ViewScope, BufferScope})
