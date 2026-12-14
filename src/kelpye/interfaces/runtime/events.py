"""Events: typed, immutable records of facts that already happened (ADR 0003).

Every Event class subclasses ``Event``. Subscribing to a class also delivers
its subclasses. Plugins define their own Events by subclassing these classes
and publish them with ``Registrar.emit``.

Delivery (the core's EventBus implements this):

- Emitting only queues the Event. Callbacks never run inside ``emit``.
  The queue is drained in publish order before the next Frame is built.
- ``cause`` is set automatically: it's the Event being handled, or the
  running command's ``CommandInvoked``, at the moment of the emit.
- ``source`` is the actor whose code caused the Event (see
  ``runtime/extension.py``), including a sub-owner from
  ``Registrar.child``, so an agent session's Events, edits and Command runs
  can all be traced back to it. Only the core publishes the concrete Event
  classes in this module (see ``Registrar.emit``).
- An Event's depth is 1 with no cause, otherwise its cause's depth + 1.
  The depth travels with the cause, into callbacks and the tasks they
  start, so it holds after the cause has left the log. An Event deeper
  than the ``events.max_depth`` Setting is dropped: not queued, logged or
  delivered, and a warning naming its source goes to the ``kelpye.events``
  logger. What a dropped Event causes is dropped too.
- An Event goes to the Subscriptions that existed when it was published and
  haven't been cancelled by the time it's delivered; ``cancel`` takes effect
  at once. Sync callbacks run in the order their Subscriptions were made,
  across all types. An async callback is started, in the same order, as a
  task owned by its subscriber that inherits the Event as its cause, and
  draining doesn't wait for it.
- An ``Exception`` in a callback is logged against its owner and doesn't
  affect other subscribers; other exceptions propagate. Failures are counted
  per owner across all its callbacks, and a callback (or async callback's
  task) that finishes without raising resets the count. An owner that
  reaches ``events.max_failures`` has all its current Subscriptions
  cancelled, and the user is told; later Subscriptions work normally.
- Records are added to the log when published.
- Within one command run, the order is: ``CommandInvoked``, then the run's
  Events in publish order (``BufferChanged`` when each Edit Group commits),
  then ``CommandCompleted`` or ``CommandFailed``.
- The queue is fully drained after each Client input is handled, before the
  next input is dispatched.
- ``Commands.run`` returns only after the Events its run published have
  been delivered to sync callbacks, unless it was called during a drain.
- While a secret prompt is active on a Client (``Prompt.read_text(secret=True)``),
  that Client's input publishes no Events except ``PromptChanged``.
- Moving Selections because the text was edited doesn't publish
  ``SelectionChanged``; only ``View.select`` does.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, NewType, Protocol

from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.hosts.host import FsChange
from kelpye.interfaces.ui.keymap import ArgValue, Bound, KeyChord, KeyState
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.config.scope import Provenance, ScopePath, ScopeRef
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.text.undo import Batch
from kelpye.interfaces.ui.view import ViewId
from kelpye.interfaces.hosts.workspace import Workspace

EventId = NewType("EventId", int)
"""Increases with every publish within a process. Never reused."""


@dataclass(frozen=True, kw_only=True)
class Event:
    """The base of all Events. Every field must be immutable.

    ``scope`` is the subject's Scope path (e.g. ``view.scope`` or
    ``buffer.scope``). Host Events use ``(host, USER, DEFAULT)``. Global
    Events use ``(USER, DEFAULT)``.
    """

    scope: ScopePath


@dataclass(frozen=True, slots=True)
class EventRecord[E: Event]:
    """An Event as delivered to callbacks and kept in the event log.

    ``cause`` is None only for raw input. ``source`` is the emitting owner,
    or ``"core"``.
    """

    id: EventId
    event: E
    cause: EventId | None
    source: str


type Callback[E: Event] = Callable[[EventRecord[E]], None | Awaitable[None]]


class Subscription(Protocol):
    def cancel(self) -> None:
        """Stop delivery. Cancelling twice does nothing."""
        ...


class EventLog(Protocol):
    def recent(self, limit: int = 200) -> Sequence[EventRecord[Event]]:
        """The most recent records from the ring buffer, newest last."""
        ...

    def get(self, id: EventId) -> EventRecord[Event] | None:
        """None once the record has been evicted from the ring buffer."""
        ...


# --- core event families -----------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class KeyInput(Event):
    """Every key a Client's keyboard handles, mouse keys and keys fed with
    ``Keyboard.feed`` included, except keys typed while a secret prompt is
    active and mouse drags. ``source`` is the key's actor: ``"user"`` for a
    key the user typed. ``scope`` is the active View's, or for a mouse key
    the View's under the pointer. ``fed`` is True for a key sent with
    ``Keyboard.feed`` (a macro replaying keys), False for one the Client sent.
    """

    chord: KeyChord
    fed: bool = False


@dataclass(frozen=True, kw_only=True)
class KeyPending(Event):
    """A Client's Pending input changed (``keymap.Pending``). ``keys`` is
    the prefix typed so far and ``args`` the Pending Arguments; both are
    empty once a command takes them or they are cleared. ``view`` is the
    View they belong to, which is the View that was active when they
    started even if focus has since moved. Used by which-key displays.
    """

    view: ViewId
    keys: tuple[KeyChord, ...]
    args: tuple[tuple[str, ArgValue], ...] = ()


@dataclass(frozen=True, kw_only=True)
class PromptChanged(Event):
    """A Client's ``Prompt.active`` changed: opened, closed, or its
    candidates or selection changed. ``view`` is the prompt View. Carries no
    input text, so a secret prompt leaks nothing.
    """

    view: ViewId


@dataclass(frozen=True, kw_only=True)
class CommandEvent(Event):
    command: str
    invocation: EventId  # id of the CommandInvoked event that started the run


@dataclass(frozen=True, kw_only=True)
class CommandInvoked(CommandEvent):
    """``args`` lists explicit arguments (a binding's included) and the
    Pending Arguments the run took for ``PendingArg`` parameters, minus any
    marked secret. For a run started from input, ``keys`` is the sequence
    that ran it and ``binding`` the binding that matched (owner, Scope, Key
    State, layer); ``source`` is the input's actor.
    """

    args: tuple[tuple[str, Any], ...] = ()
    keys: tuple[KeyChord, ...] = ()
    binding: Bound | None = None


@dataclass(frozen=True, kw_only=True)
class CommandCompleted(CommandEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class CommandFailed(CommandEvent):
    error: str
    cancelled: bool = False


@dataclass(frozen=True, kw_only=True)
class BufferEvent(Event):
    buffer: BufferId


@dataclass(frozen=True, kw_only=True)
class BufferCreated(BufferEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class BufferChanged(BufferEvent):
    """One per committed change, including undo, redo and revert.

    ``batches`` follows ``EditGroup.batches``. ``version`` is the Buffer's
    version after the change.
    """

    batches: tuple[Batch, ...]
    version: int


@dataclass(frozen=True, kw_only=True)
class BufferSaved(BufferEvent):
    location: Location


@dataclass(frozen=True, kw_only=True)
class FileChangedOnDisk(BufferEvent):
    """Sent for an open Buffer whose file changed because of something other
    than kelpye's own save. The core watches the Location of every open Buffer.
    """

    change: FsChange


@dataclass(frozen=True, kw_only=True)
class BufferTypeChanged(BufferEvent):
    """A Buffer's type changed to one with another name: ``set_type``,
    or a rule input changing (see ``text/buffer_type.py``). ``scope`` is
    the new path, so a Subscription at the previous type doesn't get it;
    Extensions attached for that type are detached. ``provenance`` is why
    the Buffer has ``type`` (``BufferTypes.chosen``)."""

    type: BufferType
    previous: BufferType
    provenance: Provenance | None


@dataclass(frozen=True, kw_only=True)
class BufferClosed(BufferEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ViewEvent(Event):
    view: ViewId


@dataclass(frozen=True, kw_only=True)
class ViewCreated(ViewEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ViewFocused(ViewEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ViewClosed(ViewEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class SelectionChanged(ViewEvent):
    selections: SelectionSet


@dataclass(frozen=True, kw_only=True)
class KeyStateChanged(ViewEvent):
    """A View's Key State changed (``View.set_key_state``)."""

    state: KeyState | None
    previous: KeyState | None


@dataclass(frozen=True, kw_only=True)
class WindowFocusChanged(ViewEvent):
    """A Client's window gained or lost the desktop's keyboard focus.
    ``view`` is that Client's active View.
    """

    focused: bool


@dataclass(frozen=True, kw_only=True)
class AppearanceChanged(ViewEvent):
    """A Client's desktop switched between light and dark (``Resize.dark``).
    ``view`` is that Client's active View; ``dark`` is None when the Client
    can't tell. See ``ClientContext.dark``.
    """

    dark: bool | None


@dataclass(frozen=True, kw_only=True)
class HostEvent(Event):
    host: HostId


@dataclass(frozen=True, kw_only=True)
class HostConnected(HostEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class HostDisconnected(HostEvent):
    reason: str


@dataclass(frozen=True, kw_only=True)
class WorkspaceOpened(Event):
    """``pending`` names the Settings this Workspace's config sets that are
    inactive until the Workspace is trusted.
    """

    workspace: Workspace
    pending: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class SettingChanged(Event):
    """``scope`` is the path from ``at`` to DEFAULT. Unlike other Events,
    this one is also delivered to Subscriptions at Scopes *under* ``at``, so a
    buffer-scoped Extension hears about USER-level changes to the Settings it reads.
    """

    setting: Setting[Any]
    at: ScopeRef


@dataclass(frozen=True, kw_only=True)
class ExtensionEvent(Event):
    extension: str  # Extension.name
    at: ScopeRef


@dataclass(frozen=True, kw_only=True)
class ExtensionAttached(ExtensionEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ExtensionDetached(ExtensionEvent):
    pass
