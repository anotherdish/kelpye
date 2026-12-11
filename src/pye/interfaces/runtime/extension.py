"""Extensions, Activation Rules and the Registrar shared by Plugins and
Extensions (ADR 0002).

Everything registered through a Registrar is owned by it and removed when
its owner is unloaded or detached. Owners never write cleanup code.

Ownership also covers things made through other interfaces. The core tracks
whose code is running (command functions, Event callbacks, Embed handlers,
spawned tasks, ``Extension.attach``, ``Plugin.activate``), and records that
owner on every Buffer created, Floating View opened, key capture started
and Tunnel opened. They are closed with the rest when the owner goes away.
A function called directly, including a Service method, runs as its
caller's owner.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, overload

from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.decoration import DecorationLayer, ViewDecorator
from pye.interfaces.ui.embed import (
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
)
from pye.interfaces.runtime.events import Callback, Event, Subscription
from pye.interfaces.runtime.service import ServiceKey
from pye.interfaces.ui.keymap import Keymap
from pye.interfaces.hosts.location import HostId
from pye.interfaces.config.scope import Provenance, ScopeKind, ScopePath, ScopeRef
from pye.interfaces.config.settings import Settings, SettingValues
from pye.interfaces.ui.view import View
from pye.interfaces.hosts.workspace import Workspace


class Registrar(Protocol):
    """A handle for contributing at one Scope, with automatic cleanup."""

    @property
    def owner(self) -> str: ...

    @property
    def scope(self) -> ScopeRef: ...

    @property
    def keymap(self) -> Keymap:
        """This owner's Keymap at ``scope``."""
        ...

    @property
    def settings(self) -> Settings: ...

    @property
    def values(self) -> SettingValues:
        """Write Setting values, by default at ``scope``."""
        ...

    def subscribe[E: Event](self, type: type[E], callback: Callback[E]) -> Subscription:
        """Subscribe to Events whose ``scope`` contains ``self.scope``. At
        USER Scope, that means every Event.
        """
        ...

    def emit(self, event: Event) -> None:
        """Queue an Event with ``source=self.owner``. ``cause`` comes from
        what is being handled (see runtime/events.py).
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
        """Call ``fn`` for the visible lines of every View whose Scope
        contains ``self.scope``, each time a Frame is built (see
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
    def embed(self, content: Browser, handler: BrowserHandler | None = None) -> BrowserEmbed:
        """Create an Embed owned by this owner (see ui/embed.py). It shows
        nothing until it is placed with ``View.set_embed`` or a
        ``decoration.EmbedBlock``.

        Raises ValueError for the reasons the content's type gives, or if
        this owner's Embeds together would exceed
        ``embed.MAX_OWNER_EMBED_BYTES``, and PermissionError when a labelled
        owner asks for a Browser.
        """
        ...

    def provide[T](self, key: ServiceKey[T], impl: T) -> None:
        """Offer ``impl`` as the Service ``key`` at ``self.scope``. An
        Extension attached to a Buffer serves that Buffer; a Plugin at USER
        Scope serves everything without a closer provider.

        At one Scope the newest provider wins, and when it goes away the
        one it replaced is back (the same rule as commands).

        Raises ValueError for a malformed key name, and PermissionError for
        a labelled owner.
        """
        ...

    def service[T](self, key: ServiceKey[T], at: ScopePath | None = None) -> T:
        """The provider of ``key`` closest along ``at`` (default: the path
        of ``self.scope``). Raises ServiceUnavailable if there is none.

        Look it up each time it is used, not once in ``activate``: the
        provider may not be loaded yet, and an object kept after its
        provider unloads is stale. A Plugin that can't work without a
        provider names that Plugin in ``Plugin.requires``.

        A call on the result is a plain call, so it runs as the caller's
        owner: ownership, ``source``, Cause and the limits on a labelled
        owner all stay the caller's. It doesn't pass through Command
        Middleware (see ADR 0011 for what that means for agents).
        """
        ...

    def provider(self, key: ServiceKey[Any], at: ScopePath | None = None) -> Provenance | None:
        """Who ``service`` would return right now, for describe commands
        and provenance views.
        """
        ...

    def at(self, scope: ScopeRef) -> Registrar:
        """A child Registrar for the same owner at another Scope, e.g. to
        give a popup View its own Keymap. It goes away with the owner, or
        when the Scope's target closes.
        """
        ...

    def spawn_task(self, coro: Awaitable[Any], *, name: str) -> None:
        """Start a task that is cancelled when the owner goes away. Its
        failures are logged against the owner.
        """
        ...

    def child(self, name: str, *, label: str | None = None) -> ChildRegistrar:
        """A sub-owner named ``"{owner}:{name}"`` with its own lifetime, for
        work done on behalf of someone else, such as one Agent Session
        (ADR 0009).
        Raises ValueError if the name is in use or isn't ``[a-z0-9-]+``.

        With ``label`` set, the child is a *labelled* owner: what it puts on
        screen can't pass for the editor's own UI. While it is acting:

        - Every View it opens, and every View showing one of its Buffers
          or Embeds, shows ``label`` in the ``owner-label`` face, which the
          core draws itself and outside the Embed: a title row on a
          Floating View, a label row on an ``EmbedBlock`` (see
          ``decoration.EmbedBlock``), or the start of the mode line on a
          split View. The label is on screen whenever any part of what it
          labels is.
        - It can't take focus: ``Layout.float(focus=True)``,
          ``Layout.focus`` and ``Keyboard.pass_through`` raise
          PermissionError. The user can still focus its Views and enter
          Pass-through into its Embeds.
        - ``ClientContext.message`` text is prefixed with ``label``.
        - ``Prompt`` and ``Keyboard`` calls raise ``Unattended``, so it
          never uses the Echo Area and never reads secret input. It asks
          the user things in its own labelled Views.
        - It can't create a Browser, read the clipboard
          (``ClientContext.read_clipboard``) or cover a View it didn't
          open (``View.set_embed`` raises PermissionError). It can add an
          ``EmbedBlock`` to any Buffer, where the core labels it.
        - It can't provide a Service (``provide`` raises PermissionError),
          or change ``read_only`` on a Buffer it didn't create
          (``Buffer.set_read_only`` raises PermissionError).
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
        """Remove everything this owner registered or created. Calling it twice does nothing."""
        ...


type ScopeTarget = View | Buffer | Workspace | HostId
"""What an Activation Rule matches against at each Scope kind."""


class Extension(ABC):
    """A configurable bundle of behaviour, attached to one Scope.

    ``Config`` is a frozen dataclass. Registering the class declares each
    field as a Setting named ``"{name}.{field}"``.

    Each field follows the default ``WorkspacePolicy``, ``"trusted"``; a
    field opts out with ``metadata={"workspace": "always"}`` or
    ``"never"``. Registering also declares ``"{name}.enabled"`` (default
    True), which an untrusted Workspace can only set to False.

    The core builds at most one instance per (class, Scope target), passing
    the Config resolved at the target's Scope path. When any of those
    resolved values changes, the instance is detached and rebuilt, with the
    ``SettingChanged`` as the cause.
    """

    name: ClassVar[str]
    Config: ClassVar[type]

    def __init__(self, config: Any) -> None:
        self.config = config

    @abstractmethod
    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        """Make the contributions. Must not block; start async work with
        ``at.spawn_task``. Cleanup on detach is automatic.
        """


@dataclass(frozen=True, slots=True)
class ActivationRule:
    """Attach ``extension`` to every target of kind ``scope`` that satisfies ``when``.

    Rules are re-checked when targets appear or change, for example when a
    Buffer is opened or saved under a new Location.

    ``scope`` must be VIEW, BUFFER, WORKSPACE or HOST; anything else raises
    ValueError when constructed.
    """

    name: str
    extension: type[Extension]
    scope: ScopeKind
    when: Callable[[ScopeTarget], bool]

    @classmethod
    def files(cls, name: str, extension: type[Extension], *globs: str) -> ActivationRule:
        """Match BUFFER targets whose Location's file name matches any of ``globs``, e.g. ``"*.py"``."""
        raise NotImplementedError
