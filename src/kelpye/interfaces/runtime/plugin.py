"""Plugins and the API they receive.

Plugins are trusted Python code that the user has enabled. They see the
core only through ``PluginApi`` and the types in ``kelpye.interfaces``.

``kelpye.interfaces`` is a stability contract, not a security boundary: any
in-process Plugin could reach core internals, which is why Plugins run only
when the user enables them. The ``user`` Plugin, the user's own
``init.py``, is expected to reach in; see ``UserApi``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from kelpye.interfaces.runtime.activity import Activities, Activity, ActivityRun
from kelpye.interfaces.text.buffer import Buffer, Buffers
from kelpye.interfaces.text.buffer_type import BufferType, BufferTypes
from kelpye.interfaces.runtime.command import ClientContext, Commands, Middleware, SaveTransform
from kelpye.interfaces.runtime.declaration import CommandRef, NoArgs, bare
from kelpye.interfaces.runtime.events import EventLog, Subscription
from kelpye.interfaces.runtime.extension import ActivationRule, ChildRegistrar, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.requirement import GlobalSettings, Requirement, Requirements
from kelpye.interfaces.runtime.trace import Profile
from kelpye.interfaces.hosts.host import Host, HostFactory
from kelpye.interfaces.ui.keymap import (
    DefaultKeys,
    KeyBind,
    KeyBindGroup,
    KeyResolver,
    KeySequence,
)
from kelpye.interfaces.ui.view_type import ViewType, ViewTypes
from kelpye.interfaces.hosts.location import HostId
from kelpye.interfaces.config.scope import GLOBAL, AnyOf, Provenance, Scope, alternatives
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.workspace import Workspaces
from kelpye.interfaces.ui.embed import EmbedInstance, EmbedSnapshot
from kelpye.interfaces.ui.view import View, ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.agent_permissions import AgentPermissions, PermissionKey, Policy
    from kelpye.interfaces.runtime.agent_sessions import AgentSessions, McpOffer
    from kelpye.interfaces.runtime.terminal import LiveTerminals
    from kelpye.interfaces.runtime.python import PythonShell
    from kelpye.interfaces.ui.faces import Faces


@dataclass(frozen=True, slots=True, init=False)
class KeyDefault:
    """In a root ``KeyOffer``: the Keymap's default (``Keymap.set_default``),
    such as a terminal sending every key to its program."""

    command: CommandRef[..., Any]
    keys: DefaultKeys = "text"

    def __init__(self, command: NoArgs[Any], keys: DefaultKeys = "text") -> None:
        if keys not in ("text", "all"):
            raise ValueError(f"a default takes \"text\" or \"all\" keys, not {keys!r:.40}")
        object.__setattr__(self, "command", bare(command))
        object.__setattr__(self, "keys", keys)


@dataclass(frozen=True, slots=True, init=False)
class KeyOffer:
    """Keys a Plugin offers (``Plugin.keys``) for ``UserApi.bind_keys``:
    ``entries`` bound into ``group``, or with ``group`` None into the
    root Keymap, at ``scope``. E.g. ``KeyOffer(FILE, KeyBind("s", buffer_save))``,
    ``KeyOffer(NEXT, KeyBind("q", ...), scope=RESULTS)``,
    ``KeyOffer(None, KeyBind("RET", ...), scope=REVIEW & NORMAL)``.
    Root offers are for the Plugin's own Buffer Types, View Types and
    Activities; groups are ``init.py``'s to place.

    Raises TypeError for an entry that isn't a ``KeyBind`` or
    ``KeyDefault`` (or that leads to a group), or a ``scope`` of anything but
    those and GLOBAL; ValueError for a ``KeyDefault`` with a group, one
    taking ``"all"`` keys with no View Type in ``scope``, more than one ``KeyDefault``, or
    the same keys twice.
    """

    group: KeyBindGroup | None
    entries: tuple[KeyBind | KeyDefault, ...]
    scope: Scope | AnyOf = GLOBAL

    def __init__(self, group: KeyBindGroup | None, *entries: KeyBind | KeyDefault,
                 scope: Scope | AnyOf = GLOBAL) -> None:
        if group is not None and not isinstance(group, KeyBindGroup):
            raise TypeError(f"an offer's group is a KeyBindGroup or None, not {type(group).__name__}")
        scopes = alternatives(scope)
        for s in scopes:
            members = s.members if isinstance(s, Scope) else (s,)
            if s != GLOBAL and not all(isinstance(m, (BufferType, Activity, ViewType)) for m in members):
                raise TypeError(f"an offer's scope is made of BufferTypes, Activities and ViewTypes, not {s!r:.60}")
        seen: set[KeySequence] = set()
        defaults = 0
        for e in entries:
            if isinstance(e, KeyBind) and isinstance(e.target, KeyBindGroup):
                raise TypeError("an offer can't place a group: where groups go is init.py's")
            if isinstance(e, KeyDefault):
                if group is not None:
                    raise ValueError("a group has no default")
                if e.keys == "all" and not all(any(isinstance(m, ViewType) for m in s.members) for s in scopes):
                    raise ValueError("a default taking every key needs a View Type in its scope")
                defaults += 1
            elif isinstance(e, KeyBind):
                if e.keys in seen:
                    raise ValueError(f"{e.keys!r} is offered twice in one KeyOffer")
                seen.add(e.keys)
            else:
                raise TypeError(f"an offer holds KeyBind and KeyDefault, not {type(e).__name__}")
        if defaults > 1:
            raise ValueError("an offer has at most one KeyDefault")
        object.__setattr__(self, "group", group)
        object.__setattr__(self, "entries", tuple(entries))
        object.__setattr__(self, "scope", scope)

    @property
    def scopes(self) -> tuple[Scope, ...]:
        """The Scopes it is bound at: each alternative of an ``AnyOf``."""
        return alternatives(self.scope)


@dataclass(frozen=True, slots=True)
class KeyConflict:
    """Two offers of the same ``keys`` (``()`` for a default), or of keys
    one under the other, in one Keymap (``UserApi.bind_keys``): ``kept``
    names who offered what is bound, ``dropped`` who offered what isn't
    (Plugin names, or ``"core"``). ``kept`` is the api's own owner where it
    had bound the keys in a way the offer can't replace."""

    keys: KeySequence
    group: KeyBindGroup | None
    scope: Scope
    kept: str
    dropped: str


class PluginApi(Registrar, Protocol):
    """A Registrar at GLOBAL Scope, plus registration and services available
    only to Plugins.
    """

    # registration (owned, removed when the Plugin unloads)
    def register_command(self, fn: Callable[..., Any]) -> None:
        """Register a function marked with ``@command`` or ``@implements``.
        Raises ValueError if it isn't marked, doesn't fit the declaration it
        implements (naming each difference), has a parameter named ``unattended`` or ``chosen``, or has an
        ``Ask`` it can't serve (see ``command.Ask``). The function runs as
        this Plugin (see ``Commands.run``).

        An ``AbstractCommand`` may have several implementations. The user's
        own runs, else that of the Plugin enabled last;
        ``CommandSpec.shadows`` holds the one it overrides, which is back
        when the owner unloads. Any other name registered twice raises
        ValueError, except by the owner that registered it, whose newest
        function runs (redefining one in the Python Console).
        """
        ...

    def preset(self, name: str, *, label: str | None = None) -> ChildRegistrar:
        """A child owner (``Registrar.child``, same naming, lifetime and
        errors) for values the user chose from this Plugin, such as a theme
        or a prettyview preset: its Setting values and Keymaps, and those of
        its own children, are in the ``"configured"`` Layer rather than
        ``"plugin"``, so they beat every Plugin's defaults and lose to
        Directory Config and ``init.py``. Switching presets is closing one
        and making another.
        """
        ...

    def declare_setting(self, setting: Setting[Any]) -> None:
        """Raises ValueError if the name is taken."""
        ...

    def present_notifications(self) -> Subscription:
        """Draw ``TIMED`` and ``MANUAL`` notifications (``ui/notification.py``)
        in place of the Echo Area, until cancelled or this Plugin goes away.
        Raises RuntimeError while another Plugin presents them.
        """
        ...

    def register_extension(self, cls: type[Extension]) -> None:
        """Also declares the Extension's Config Settings (see Extension)."""
        ...

    def add_rule(self, rule: ActivationRule) -> None: ...

    def register_buffer_type(self, type: BufferType) -> None:
        """Register ``type``, owned by this Plugin (see
        ``text/buffer_type.py``). Contributions waiting at it apply now.
        The same Plugin registering the name again (a Reload) replaces the
        value: its label, doc and parent, within the same family. Buffers
        of the type then show the new value.

        Raises ValueError if ``type.parent`` is None or isn't registered,
        if another Plugin registered the name, if the name is a core
        type's, or if the name was a type of the other family before.
        Raises PermissionError for a type descending from another Plugin's
        owned type.
        """
        ...

    def buffer_type_files(self, type: BufferType, *globs: str) -> None:
        """File Buffers whose file name matches any of ``globs`` take the
        file type ``type``, matched as ``ActivationRule.files`` matches.
        ``type`` needn't be registered yet; the rule is skipped until it
        is; one that turns out to be owned is never chosen. Raises
        ValueError like ``ActivationRule.files``, and for a type registered
        as owned.
        """
        ...

    @property
    def buffer_types(self) -> BufferTypes: ...

    def register_view_type(self, type: ViewType) -> None:
        """Register ``type``, owned by this Plugin (``ui/view_type.py``), so
        Views can be in it. Contributions waiting at it apply from then on.
        The same Plugin registering the name again replaces the value: its
        label, doc and parent, within its family.

        When the Plugin goes away, Views leave the type and take
        ``ui.initial_view_types`` for its family. Through a Reload they stay
        in a type that is registered again by its end.

        Raises ValueError if ``type.parent`` isn't registered, if another
        Plugin or the core registered the name, or to change its family.
        """
        ...

    @property
    def view_types(self) -> ViewTypes: ...

    def register_activity(self, activity: Activity) -> None:
        """Register ``activity``, owned by this Plugin (``runtime/activity.py``).
        The same Plugin registering the name again (a Reload) replaces the
        value: its label and doc. Raises TypeError for anything but an
        Activity, ValueError if another Plugin registered the name.
        """
        ...

    def begin(self, activity: Activity) -> ActivityRun:
        """Begin a run of ``activity``: its Scope joins every View's path
        until the run closes. Publishes ``ActivityStarted``, and
        ``ActivityEnded`` when it ends. A run is timed as the spans
        ``activity.begin`` and ``activity.end``, with the ``activity``'s name
        as a Span Label.

        Raises ValueError if ``activity`` isn't registered, and
        PermissionError if another Plugin registered it.
        """
        ...

    @property
    def activities(self) -> Activities: ...

    def add_middleware(self, middleware: Middleware) -> None: ...

    def add_save_transform(self, fn: SaveTransform, *, order: int = 0) -> None: ...

    def provide_hosts(self, type: str, factory: HostFactory) -> None:
        """Handle Host configs whose ``type`` is this value, e.g. ``"ssh"``."""
        ...

    def keep(self, save: Callable[[], bytes]) -> bytes | None:
        """Keep state over a Reload, in memory and never on disk. Returns what
        this Plugin's previous load saved, None if nothing is kept; ``save``
        is called for the next load, once, when a Reload unloads this one: its
        tasks have ended and nothing it owns is closed yet. This load's modules
        are out of ``sys.modules`` by then, so ``save`` imports nothing.

        If the Reload rolls back, the restored load gets what it saved itself.
        A Plugin the new configuration leaves out finds it when a later Reload
        enables it again; ``UserApi.disable`` saves nothing. The value outlives
        the code that wrote it, so check it as input: drop one that can't be
        read, with a notification, rather than raise, which fails the Reload.
        If ``save`` raises, the user is told and nothing is kept.

        Call it once, from ``Plugin.activate``; RuntimeError anywhere else, so
        neither ``init.py``, another Plugin nor an agent reads or replaces it.
        """
        ...

    # services
    @property
    def commands(self) -> Commands: ...

    @property
    def buffers(self) -> Buffers: ...

    @property
    def workspaces(self) -> Workspaces: ...

    @property
    def events(self) -> EventLog: ...

    @property
    def keys(self) -> KeyResolver: ...

    @property
    def faces(self) -> Faces:
        """Read-only explanations of how faces resolve (``ui/faces.py``),
        for ``face-describe`` and agents."""
        ...

    @property
    def config_dir(self) -> Path | None:
        """The user's config directory, the one holding ``init.py``; None
        when the core runs without one. Plugins read user files from it,
        e.g. the theme Plugin's ``<config>/themes``."""
        ...

    @property
    def profile(self) -> Profile:
        """Profiling control and results (see ``runtime/trace.py``), read by
        describe commands and by agents for "what was slow".
        """
        ...

    def active_client(self) -> ClientContext | None:
        """The most recently active Client, or None if none is attached."""
        ...

    def clients(self) -> Sequence[ClientContext]:
        """Every attached Client, in attach order."""
        ...

    @property
    def agent_permissions(self) -> AgentPermissions:
        """Every Agent Permission and its configured policy (``runtime/agent_permissions.py``)."""
        ...

    def grant(self, session: str, permission: str) -> None:
        """Let the session whose owner is ``session`` use ``permission`` for the
        rest of the session, as an answer of "for this session" does
        (``runtime/agent_permissions.py``); ``deny`` still wins. Granting one it holds
        does nothing. Publishes ``AgentPermissionChanged``. Raises, checked in
        this order, PermissionError when the actor is an Agent Session, and
        KeyError for an unknown session or a Permission that isn't registered. A
        command that grants what the user picks asks with ``answerer=USER``
        (``ui/prompt.py``), so an agent can't pick its own grant.
        """
        ...

    def revoke(self, session: str, permission: str) -> None:
        """End a session's grant of ``permission``: later uses are checked again;
        what it is running or registered stays. Revoking one not held does
        nothing. Publishes ``AgentPermissionChanged`` when it was held. Raises
        PermissionError when the actor is an Agent Session, and KeyError for
        an unknown session.
        """
        ...

    @property
    def python(self) -> PythonShell:
        """The core's Python Shell (``runtime/python.py``), created on first
        use.
        """
        ...

    @property
    def agent_sessions(self) -> AgentSessions:
        """Every Agent Session, live or kept (``runtime/agent_sessions.py``)."""
        ...

    def offer_mcp_server(self, offer: McpOffer) -> Subscription:
        """Offer an MCP server to the agents kelpye launches, while the user
        has turned it on (``runtime/agent_sessions.py``). Closing the
        Subscription, or disabling the Plugin, withdraws it. Raises
        ValueError if the name is taken, KeyError if its gate isn't
        declared, and ConfigurationRefused for an Agent Session."""
        ...

    @property
    def terminals(self) -> LiveTerminals:
        """Every live terminal, whoever started it (``runtime/terminal.py``)."""
        ...

    @property
    def requirements(self) -> Requirements:
        """What enabled Plugins need on this machine (``runtime/requirement.py``)."""
        ...

    async def read_embed(self, instance: EmbedInstance) -> EmbedSnapshot:
        """What one Embed instance shows, whoever owns it. Raises ValueError for an
        instance that doesn't exist: an instance exists while its Embed is
        placed in that View, whether or not the Client has reported it
        ready.
        """
        ...

    def view(self, id: ViewId) -> View | None:
        """The open View with this id in any Client's Layout: in the tree,
        floating, or the prompt View. None once it has closed. Events and
        ``EmbedInstance`` carry ids; this turns one back into the View.
        """
        ...

    def visit_waiting(self, buffer: Buffer) -> bool:
        """A Visit is waiting for ``buffer`` (``ui/visit.py``): ``visit-done``
        and ``visit-cancel`` finish it. Lets a Plugin's quit commands finish
        the Visit rather than leave the opener waiting.
        """
        ...

    def client_for(self, view: View) -> ClientContext | None:
        """The Client whose Layout holds ``view``, or None if the View has
        closed. Event callbacks use this, since "most recently active" is
        wrong when several Clients are attached.
        """
        ...

    def extensions(self, at: ScopeTarget) -> Sequence[tuple[str, Scope, Provenance]]:
        """Extensions attached to ``at`` and, for a View, to its Buffer: (Extension.name, the Scope it's
        attached at, the rule that attached it, or ``"attached by {owner}"``).
        Used by describe and provenance views.
        """
        ...

    def extension_types[E: Extension](self, base: type[E]) -> Sequence[type[E]]:
        """Registered Extension classes that are ``base`` or subclass it, in
        registration order, whichever Plugin registered them. This is how a
        Plugin finds the Extensions written for it (e.g. every Picker).
        Raises TypeError if ``base`` isn't a class.
        """
        ...

    async def host(self, id: HostId) -> Host:
        """Get the Host, connecting it if needed.

        Raises HostUnavailable if the Host isn't configured (the global
        ``hosts`` Setting), can't be reached, or was lost and isn't
        reconnected yet (between ``HostDisconnected`` and ``HostConnected``).
        """
        ...


@dataclass(frozen=True, slots=True)
class Patch:
    """One attribute replaced through ``UserApi.patch``."""

    target: str  # e.g. "kelpye.implementations.core.buffers.Buffers.save"
    original: Any
    replacement: Any


class UserApi(PluginApi, Protocol):
    """What ``init.py`` receives. ``init.py`` is a module that defines
    ``activate(api: UserApi)``, sync or async; it is the ``user`` Plugin.

    ``config-reload`` runs it again: its module body, then ``activate``
    with a fresh ``UserApi``. What the previous run registered, Setting
    values and bindings changed since included, is removed first.

    If ``activate`` raises at startup, everything it registered is removed,
    the core runs the starter configuration (``kelpye_core_plugins/starter.py``)
    instead, and the traceback is shown in the Init Report, the ``*init*``
    Buffer; fixing the file and running ``config-reload`` loads it without
    a restart. If it raises in a Reload, the previous configuration is
    restored.

    Its own Setting values and Keymaps are in the ``"user"`` Layer; its
    children's are in ``"plugin"`` (see ``Layer``). Values and bindings
    written while ``init.py`` runs record that file and line
    (``Provenance.file`` and ``line``, ``Bound.file`` and ``line``), so
    describe commands say where they were set.

    Nothing is bound or permitted for a Plugin's commands until ``init.py``
    says so: Plugins offer ``keys`` and ``agent_permissions`` for it to
    bind (``bind_keys``) and merge.
    """

    def bind_keys(self, *plugins: type[Plugin]) -> Sequence[KeyConflict]:
        """Bind what the core (``core_defaults.CORE_KEYS``, in the first call
        of a load only) and each of ``plugins`` offer (``Plugin.keys``) in this api's own Keymaps: each
        offer into its group's Keymap, or its root Keymap, at each of its
        ``scopes``. ``Bound.offered_by`` names who
        offered each binding, and its file and line are this call's.

        Two offers of the same keys in the same Keymap, or of keys one
        under the other, conflict: the Plugin enabled later wins, and each
        conflict is returned and reported in the Init Report as a warning,
        never raised. An offer never replaces keys this api already bound to
        lead to a group: that is a conflict it loses. What ``init.py`` binds after this call replaces an
        offer at the same keys, as any later ``bind`` does.

        Raises ValueError for a Plugin that isn't enabled.
        """
        ...

    def enable(self, plugin: type[Plugin], **config: Any) -> None:
        """Activate ``plugin`` (and first, its ``requires``), e.g.
        ``api.enable(EvilPlugin, escape_keys="jj")`` with the class imported
        from ``kelpye_core_plugins`` or a pip package. ``config`` sets GLOBAL
        values for its Settings: ``key`` is the Setting ``f"{plugin.name}.{key}"``,
        and an unknown one raises KeyError. The values are written in the
        ``"user"`` Layer, so they beat what the Plugin's ``activate`` writes,
        and a later ``api.values`` write replaces them. Enabling it again only applies
        ``config``. Nothing else enables a Plugin.

        An enabled Plugin is identified by its ``name``. Raises TypeError if
        ``plugin`` isn't a Plugin class, and ValueError if its name is
        invalid or reserved (``"user"``, ``"core"``) or a different class
        with that name is enabled, or if its ``agent_permissions`` name a
        Permission it doesn't register (see ``Plugin``).
        """
        ...

    def configure(self, extension: type[Extension], **fields: Any) -> None:
        """Set GLOBAL values for ``extension``'s Config Settings by
        field name (``enabled`` included), e.g.
        ``api.configure(BuffersPicker, keys={...})`` sets
        ``"{extension.name}.keys"``. Like ``enable``'s ``config``, the values
        are this api's owner's, in its Layer, and record the config file and
        line that set them.

        Raises ValueError if ``extension`` isn't registered (enable the
        Plugin that registers it first) or a value is invalid, and KeyError
        for an unknown field, before setting anything.
        """
        ...

    def disable(self, plugin: type[Plugin]) -> None:
        """Unload ``plugin`` and, first, every enabled Plugin that requires
        it, newest first. Everything they registered or own is removed, as are
        the keys ``bind_keys`` bound from their offers, and commands they shadowed are back. Does nothing if it isn't enabled.
        Raises like ``enable`` for an invalid argument, so the ``user``
        Plugin can't be disabled.
        """
        ...

    @property
    def core(self) -> Any:
        """The core object itself. Its services are plain attributes that
        the core looks up each time it uses them, so replacing or wrapping
        one takes effect immediately. Nothing behind this has a stability
        promise, except that ``core.tracer`` is the core's ``Tracer``
        (``kelpye.implementations.core.interfaces.trace``), where exporters are
        attached.
        """
        ...

    def patch(self, obj: Any, attr: str, wrapper: Callable[[Any], Any]) -> None:
        """Replace ``obj.attr`` with ``wrapper(original)``. The patch is
        undone when ``init.py`` is reloaded or unloaded, and is listed by
        ``patches`` so describe commands can show what was changed.
        """
        ...

    def patches(self) -> Sequence[Patch]: ...


class Plugin(ABC):
    """A unit of trusted code. It runs only if the user's ``init.py`` passes
    the class to ``UserApi.enable``. Installed Plugins declare a
    ``kelpye.plugins`` entry point under their ``name``, which plugins-show
    lists without importing them.

    Reload (``config-reload``) imports every module under the top-level
    package of each such entry point again, and the config directory's
    modules, so:

    - Importing a Plugin's modules has no side effects: everything it
      contributes happens in ``activate``, through the api, and is removed
      when it unloads.
    - Module-level state is rebuilt on each Reload; state that must outlive
      one is handed to the next load (``PluginApi.keep``).
    - Objects of the previous load still reachable after a Reload (its
      modules or Plugin classes, kept by a cache, a thread or another
      module) are listed in the Init Report. Plugin classes from other
      packages still work but aren't reloaded, and nor are compiled
      extension modules, kelpye itself or third-party libraries.

    ``name`` identifies the Plugin once enabled and prefixes its Settings.
    ``requires`` lists Plugin classes that must be activated first. Version
    constraints between Plugins belong in their packages' dependencies,
    which pip or uv resolve; plugins-show shows the installed version.
    ``capabilities`` is declared metadata and isn't enforced yet.

    A Plugin offers defaults that ``init.py`` applies, never the Plugin
    itself, so the user's file says what is bound and allowed:

    - ``keys``: ``KeyOffer`` values: bindings into Key Bind Groups (``FILE``,
      ``NEXT``, its own), and root bindings for its own Buffer Types, View
      Types and Activities. ``UserApi.bind_keys`` binds them; where a
      group is reached from (``M-m f``) is ``init.py``'s to say.
    - ``agent_permissions``: Agent Permission rules for its own commands and
      Agent Tools, merged with ``api.values.update(AGENT_PERMISSIONS, ...)``.
      Every key must be a Permission of its own (a Command it only
      implements is its declarer's), or a ``Glob``
      that only they match; ``enable`` raises ValueError otherwise.
    """

    name: ClassVar[str]
    requires: ClassVar[tuple[type[Plugin], ...]] = ()
    capabilities: ClassVar[frozenset[str]] = frozenset()
    keys: ClassVar[tuple[KeyOffer, ...]] = ()
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({})

    @classmethod
    def requirements(cls, settings: GlobalSettings) -> Sequence[Requirement]:
        """What this Plugin needs under ``settings`` (``runtime/requirement.py``),
        e.g. a package only while the feature using it is on. The core calls
        it after each load and whenever a GLOBAL Setting changes, so it is
        quick and has no side effects. If it raises, the error is reported
        against the Plugin and its previous answer stands.
        """
        return ()

    @abstractmethod
    def activate(self, api: PluginApi) -> None:
        """Register contributions. If this raises, everything registered so
        far is removed and the Plugin is reported as failed.

        Activation is synchronous so ``UserApi.enable`` can report the result
        at once. Work that needs to await (loading an index, starting a
        process) goes in ``api.spawn_task``; the task belongs to the Plugin
        and is cancelled when it is disabled.
        """
