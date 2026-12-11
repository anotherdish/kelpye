"""Extensions, Activation Rules and the Registrar shared by Plugins and
Extensions (ADR 0002).

Everything registered through a Registrar is owned by it and removed when
its owner is unloaded or detached. Owners never write cleanup code.

Ownership also covers things made through other interfaces. The core tracks
whose code is running (command functions, Event callbacks, spawned tasks,
``Extension.attach``, ``Plugin.activate``), and records that owner on every
Buffer created, Floating View opened and key capture started. They are
closed with the rest when the owner goes away.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.decoration import DecorationLayer, ViewDecorator
from pye.interfaces.runtime.events import Callback, Event, Subscription
from pye.interfaces.ui.keymap import Keymap
from pye.interfaces.hosts.location import HostId
from pye.interfaces.config.scope import ScopeKind, ScopeRef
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
        work done on behalf of someone else, such as one agent session.
        Raises ValueError if the name is in use or isn't ``[a-z0-9-]+``.

        With ``label`` set, the child is a *labelled* owner: what it puts on
        screen can't pass for the editor's own UI. While it is acting:

        - Every View it opens shows ``label`` in the ``owner-label`` face,
          which the core draws itself: a title row on a Floating View, or
          the start of the mode line on a split View.
        - It can't take focus: ``Layout.float(focus=True)`` and
          ``Layout.focus`` raise PermissionError. The user can still focus
          its Views.
        - ``ClientContext.message`` text is prefixed with ``label``.
        - ``Prompt`` and ``Keyboard`` calls raise ``Unattended``.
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
