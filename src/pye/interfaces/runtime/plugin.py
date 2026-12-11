"""Plugins and the API they receive (ADR 0002, 0005, 0006).

Plugins are trusted Python code that the user has enabled. They see the
core only through ``PluginApi`` and the types in ``pye.interfaces``.

``pye.interfaces`` is a stability contract, not a security boundary: any
in-process Plugin could reach core internals, which is why Plugins run only
when the user enables them (ADR 0005). The ``user`` Plugin, the user's own
``init.py``, is expected to reach in; see ``UserApi``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

from pye.interfaces.text.buffer import Buffers
from pye.interfaces.runtime.command import ClientContext, Commands, Middleware, SaveTransform
from pye.interfaces.runtime.events import EventLog
from pye.interfaces.runtime.extension import ActivationRule, Extension, Registrar
from pye.interfaces.hosts.host import Host, HostFactory
from pye.interfaces.ui.keymap import KeyResolver
from pye.interfaces.hosts.location import HostId
from pye.interfaces.config.scope import Provenance, ScopePath, ScopeRef
from pye.interfaces.config.settings import Setting
from pye.interfaces.hosts.workspace import Workspaces
from pye.interfaces.ui.view import View, ViewId


class PluginApi(Registrar, Protocol):
    """A Registrar at USER Scope, plus registration and services available
    only to Plugins.
    """

    # registration (owned, removed when the Plugin unloads)
    def register_command(self, fn: Callable[..., Any]) -> None:
        """Register a function marked with ``@command``. Raises ValueError if
        it isn't marked or has a parameter named ``unattended``.

        Registering a name that exists replaces that command: the newest
        registration wins, and ``CommandSpec.shadows`` holds the one it
        replaced. Unloading the owner restores the previous one. This is
        how a user redefines a built-in command.
        """
        ...

    def declare_setting(self, setting: Setting[Any]) -> None:
        """Raises ValueError if the name is taken."""
        ...

    def register_extension(self, cls: type[Extension]) -> None:
        """Also declares the Extension's Config Settings (see Extension)."""
        ...

    def add_rule(self, rule: ActivationRule) -> None: ...

    def add_middleware(self, middleware: Middleware) -> None: ...

    def add_save_transform(self, fn: SaveTransform, *, order: int = 0) -> None: ...

    def provide_hosts(self, type: str, factory: HostFactory) -> None:
        """Handle Host configs whose ``type`` is this value, e.g. ``"ssh"``."""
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

    def active_client(self) -> ClientContext | None:
        """The most recently active Client, or None if none is attached."""
        ...

    def view(self, id: ViewId) -> View | None:
        """The open View with this id in any Client's Layout: in the tree,
        floating, or the prompt View. None once it has closed. Events and
        ``EmbedInstance`` carry ids; this turns one back into the View.
        """
        ...

    def client_for(self, view: View) -> ClientContext | None:
        """The Client whose Layout holds ``view``, or None if the View has
        closed. Event callbacks use this, since "most recently active" is
        wrong when several Clients are attached.
        """
        ...

    def extensions(self, at: ScopePath) -> Sequence[tuple[str, ScopeRef, Provenance]]:
        """Extensions attached along ``at``: (Extension.name, the Scope it's
        attached at, the rule that attached it). Used by describe and
        provenance views.
        """
        ...

    async def host(self, id: HostId) -> Host:
        """Get the Host, connecting it if needed.

        Raises HostUnavailable if the Host isn't configured at USER Scope or
        can't be reached.
        """
        ...


@dataclass(frozen=True, slots=True)
class Patch:
    """One attribute replaced through ``UserApi.patch``."""

    target: str  # e.g. "pye.implementations.core.buffers.Buffers.save"
    original: Any
    replacement: Any


class UserApi(PluginApi, Protocol):
    """What ``init.py`` receives. ``init.py`` is a module that defines
    ``activate(api: UserApi)``, sync or async; it is the ``user`` Plugin.

    If ``activate`` raises, everything it registered is removed, the core
    starts with the bundled default Plugins, and the traceback is shown.
    """

    def enable(self, name: str, **config: Any) -> None:
        """Load and activate the Plugin ``name`` (and first, its
        ``requires``). ``config`` sets USER-Scope values for its Settings.
        Raises KeyError if no such Plugin is installed. Nothing else enables
        a Plugin.
        """
        ...

    @property
    def core(self) -> Any:
        """The core object itself. Its services are plain attributes that
        the core looks up each time it uses them, so replacing or wrapping
        one takes effect immediately. Nothing behind this has a stability
        promise.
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
    """A unit of trusted code, found through the ``pye.plugins`` entry point
    or the user's plugin directory. It loads only if the user's ``init.py``
    enables it with ``UserApi.enable``.

    ``requires`` lists Plugins that must be activated first. ``capabilities``
    is declared metadata (ADR 0005) and isn't enforced yet.
    """

    name: ClassVar[str]
    version: ClassVar[str]
    requires: ClassVar[tuple[str, ...]] = ()
    capabilities: ClassVar[frozenset[str]] = frozenset()

    @abstractmethod
    def activate(self, api: PluginApi) -> None | Awaitable[None]:
        """Register contributions. If this raises, everything registered so
        far is removed and the Plugin is reported as failed.
        """
