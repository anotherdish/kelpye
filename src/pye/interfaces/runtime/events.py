"""Events: typed, immutable records of facts that already happened (ADR 0003).

Every Event class subclasses ``Event``. Subscribing to a class also delivers
its subclasses. Plugins define their own Events by subclassing these classes
and publish them with ``Registrar.emit``.

Delivery (the core's EventBus implements this):

- Emitting only queues the Event. Callbacks never run inside ``emit``.
  The queue is drained in publish order before the next Frame is built.
- ``cause`` is set automatically: it's the Event being handled, or the
  running command's ``CommandInvoked``, at the moment of the emit.
- ``source`` is the owner whose code caused the Event, including a
  sub-owner from ``Registrar.child``, so an agent session's Events,
  edits and Command runs can all be traced back to it.
- A causal chain deeper than the ``events.max_depth`` Setting is dropped
  and reported.
- Sync callbacks run in subscription order. An async callback is started as
  a task owned by its subscriber, and draining doesn't wait for it.
- An exception in a callback is logged against its owner and doesn't affect
  other subscribers. An owner that fails ``events.max_failures`` times in a
  row has its Subscriptions cancelled, and the user is told.
- Within one command run, the order is: ``CommandInvoked``, then the run's
  Events in publish order (``BufferChanged`` when each Edit Group commits),
  then ``CommandCompleted`` or ``CommandFailed``.
- The queue is fully drained after each Client input is handled, before the
  next input is dispatched.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, NewType, Protocol

from pye.interfaces.text.buffer import BufferId
from pye.interfaces.hosts.host import FsChange
from pye.interfaces.ui.keymap import KeyChord
from pye.interfaces.hosts.location import HostId, Location
from pye.interfaces.config.scope import ScopePath, ScopeRef
from pye.interfaces.text.selection import SelectionSet
from pye.interfaces.config.settings import Setting
from pye.interfaces.text.undo import Batch
from pye.interfaces.ui.view import ViewId
from pye.interfaces.hosts.workspace import Workspace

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
    """Every key a Client sends, mouse keys included, except keys typed
    while a secret prompt is active and mouse drags. Kept for describe-key
    and a log of recent keys.
    """

    chord: KeyChord


@dataclass(frozen=True, kw_only=True)
class KeyPending(Event):
    """A Client's unfinished key sequence changed. ``keys`` is the prefix
    typed so far, and is empty once the sequence completes or is abandoned.
    ``view`` is that Client's active View. Used by which-key displays.
    """

    view: ViewId
    keys: tuple[KeyChord, ...]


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
    """``args`` lists explicit arguments, minus any marked secret."""

    args: tuple[tuple[str, Any], ...] = ()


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
    than pye's own save. The core watches the Location of every open Buffer.
    """

    change: FsChange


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
class WindowFocusChanged(ViewEvent):
    """A Client's window gained or lost the desktop's keyboard focus.
    ``view`` is that Client's active View.
    """

    focused: bool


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
