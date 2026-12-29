"""Events: typed, immutable records of facts that already happened.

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
- ``Commands.run`` starts a run from code not nested in another only after
  the Events already queued have been delivered to sync callbacks, and returns
  only after the Events its run published have been delivered, unless it
  was called during a drain.
- While a secret prompt is active on a Client (``Prompt.read_text(secret=True)``),
  that Client's input publishes no Events except ``PromptChanged``.
- Moving Selections because the text was edited doesn't publish
  ``SelectionChanged``; only ``View.select`` does.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NewType, Protocol

from kelpye.interfaces.config.scope import Provenance, Scope, ScopePath
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.host import FsChange
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.hosts.workspace import CurrentReason, TrustSource, Workspace, WorkspaceBinding
from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.undo import Batch
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.keymap import ArgValue, Bound, KeyChord
from kelpye.interfaces.ui.view import ViewId
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:  # provider.py imports trace.py, and activity.py extension.py, which import this module
    from kelpye.interfaces.runtime.activity import Activity, EndReason
    from kelpye.interfaces.runtime.provider import ProviderRef

EventId = NewType("EventId", int)
"""Increases with every publish within a process. Never reused."""


@dataclass(frozen=True, kw_only=True)
class Event:
    """The base of all Events. Every field must be immutable.

    ``scope`` is the subject's Scope path (e.g. ``view.scope_path`` or
    ``buffer.scope_path``). Host Events use ``(directory(host), GLOBAL)``.
    Global Events use ``GLOBAL_PATH``.
    """

    scope: ScopePath


@dataclass(frozen=True, slots=True)
class EventRecord[E: Event]:
    """An Event as delivered to callbacks and kept in the event log.

    ``cause`` is None only for raw input and startup's ``LoadEnded``. ``source`` is the emitting owner,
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
class BufferMoved(BufferEvent):
    """A Buffer's ``location`` or ``directory`` changed: ``Buffers.move``,
    ``Buffers.save(to=)`` (before its BufferSaved) or ``Buffers.set_directory``.
    ``scope`` is the new path, so a Subscription at a DIRECTORY Scope it
    left doesn't get it.
    """

    location: Location | None
    previous_location: Location | None
    directory: Location
    previous_directory: Location


@dataclass(frozen=True, kw_only=True)
class FileMoved(Event):
    """``Buffers.move`` moved the file or directory ``source`` to ``target``
    (or only the Buffer of a file never saved), after each Buffer's
    ``BufferMoved``. A global Event."""

    source: Location
    target: Location


@dataclass(frozen=True, kw_only=True)
class BufferWorkspaceChanged(BufferEvent):
    """A Buffer's ``workspace_binding`` changed after it was created (see
    ``Buffer.workspace_binding``); Activation Rules have been checked again."""

    binding: WorkspaceBinding | None
    previous: WorkspaceBinding | None


@dataclass(frozen=True, kw_only=True)
class BufferClosed(BufferEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class TerminalEnded(BufferEvent):
    """The program of a live terminal (``runtime/terminal.py``) exited. The core keeps its Buffer; a Plugin may close it.
    ``exit_code`` is negative for a signal, None when it isn't known."""

    exit_code: int | None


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
class ViewSwitched(ViewEvent):
    """A View other than a prompt View now shows ``buffer`` instead of
    ``previous``: ``View.show``, or the switch when ``previous`` closed
    (``Buffers.close``). ``scope`` is the View's new path. Not published
    for showing the Buffer already shown, nor for a View's first Buffer
    (``ViewCreated``).
    """

    previous: BufferId
    buffer: BufferId


@dataclass(frozen=True, kw_only=True)
class ZoomChanged(ViewEvent):
    """Containers holding ``view`` were zoomed (``Layout.zoom``) or unzoomed:
    ``Layout.unzoom``, focusing or opening a View they hid, or closing the
    View they showed.
    """

    zoomed: bool


@dataclass(frozen=True, kw_only=True)
class SelectionChanged(ViewEvent):
    selections: SelectionSet


@dataclass(frozen=True, kw_only=True)
class ViewTypesChanged(ViewEvent):
    """A View entered or left View Types (``View.enter``): ``types`` are the
    ones it is in now. Changing type within a family is both, ``INSERT``
    entered and ``NORMAL`` left. Its Scope path is the one after the change,
    so subscribe at GLOBAL, not at a type, to see that type left."""

    types: tuple[ViewType, ...]
    entered: tuple[ViewType, ...]
    left: tuple[ViewType, ...]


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
class ClientEvent(Event):
    """About one attached Client (``Core.attach``); ``scope`` is
    ``GLOBAL_PATH``. Agent Sessions aren't Clients and publish none."""

    client: ClientId


@dataclass(frozen=True, kw_only=True)
class ClientAttached(ClientEvent):
    """A Client attached: published once its Layout has its first View,
    after that View's ``ViewCreated`` and ``ViewFocused``. Sync
    subscribers run before the first Frame, so one can add to the Layout
    (e.g. a tab bar) before anything is drawn. ``name`` is
    ``Hello.client_name``, self-reported.
    """

    name: str


type DetachReason = Literal["closed", "detached", "dropped", "core-closed"]
"""Why a Client detached (``ClientDetached``):

- ``"closed"``: the Client closed its Session (``Session.close``; over the
  Wire, its connection ending).
- ``"detached"``: ``ClientContext.detach``, e.g. ``window-close`` or
  exiting the editor.
- ``"dropped"``: the core detached it for a failure (``Exit.error``): it
  fell too far behind or broke the Wire contract.
- ``"core-closed"``: ``Core.close``.
"""


@dataclass(frozen=True, kw_only=True)
class ClientDetached(ClientEvent):
    """A Client detached, after its Views closed. ``reason`` says why."""

    reason: DetachReason


@dataclass(frozen=True, kw_only=True)
class CurrentWorkspaceChanged(ClientEvent):
    """A Client's Current Workspace (``ClientContext.workspace``) changed;
    the record's ``source`` is the actor that changed it."""

    workspace: Workspace
    previous: Workspace | None
    reason: CurrentReason


@dataclass(frozen=True, kw_only=True)
class HostEvent(Event):
    host: HostId


@dataclass(frozen=True, kw_only=True)
class HostConnected(HostEvent):
    """A Host from the ``hosts`` Setting connected, first or again after
    ``HostDisconnected``; ``PluginApi.host`` now gives the new Host. Never
    for the local Host. ``scope`` is ``GLOBAL_PATH``.
    """


@dataclass(frozen=True, kw_only=True)
class HostDisconnected(HostEvent):
    """A connected Host was lost: ``reason`` is what its ``closed`` returned.
    Once per loss, never when the core closes it. Until ``HostConnected``,
    ``PluginApi.host`` raises HostUnavailable while the core reconnects.
    ``scope`` is ``GLOBAL_PATH``.
    """

    reason: str


@dataclass(frozen=True, kw_only=True)
class WorkspaceOpened(Event):
    """``scope`` is the root directory's path. Its config file's values
    are reported by ``ConfigFileLoaded``."""

    workspace: Workspace


@dataclass(frozen=True, kw_only=True)
class WorkspaceTrustChanged(Event):
    """``root`` and what is beneath it became trusted (with ``source``) or,
    ``trusted`` False, no longer are. ``scope`` is the root directory's path."""

    root: Location
    trusted: bool
    source: TrustSource | None


@dataclass(frozen=True, kw_only=True)
class ConfigFileLoaded(Event):
    """A directory's ``.kelpye/settings.toml`` (``file``) was read, or read
    again after it changed (``hosts/workspace.py``). Its values are at its
    directory's Scope (``file.parent.parent``); ``scope`` is that
    directory's path.

    - ``workspace``: the directory's Workspace; None if it has none.
    - ``pending``: Settings it sets that are inactive until the directory
      is trusted (``Workspaces.trust_of``, ``WorkspacePolicy``).
    - ``ignored``: declared Settings it sets that never apply from a
      directory file: values that fail validation, and Settings that are
      ``workspace="never"``, read only globally, ``code_only`` or
      ``user_only``.
    - ``unknown``: how many names it sets that no one declares. They are
      counted, never named, so no text from the file reaches the Event log
      or an Agent Session's Event Feed; neither does any value.
    """

    file: Location
    workspace: Workspace | None
    pending: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()
    unknown: int = 0


@dataclass(frozen=True, kw_only=True)
class LoadEnded(Event):
    """A load of the configuration (``kind``: at startup, or a Reload by
    ``config-reload``) has finished running ``init.py``, and the
    Configuration now in effect is in place: every Plugin it enables is
    active and every value it writes is set, whatever the outcome (a
    failed load's fallback or restored configuration included).

    Published once per load, before its Init Report is built. The core
    delivers it to sync callbacks first, and the load lasts until they
    return, so a WARNING or ERROR they raise (``Registrar.notifications``)
    is in that Init Report. Use it for work that needs the whole Configuration, such as
    the ``theme`` Plugin applying ``theme.name`` to every declared face.

    ``scope`` is ``GLOBAL_PATH``. Its record's ``source`` is ``"core"``;
    its ``cause`` is the ``CommandInvoked`` of the ``config-reload`` run
    for a Reload, and None at startup.
    """

    kind: Literal["startup", "reload"]


@dataclass(frozen=True, kw_only=True)
class SettingChanged(Event):
    """``scope`` is the path from ``at`` to GLOBAL. Unlike other Events,
    this one is also delivered to Subscriptions at Scopes *under* ``at``, so a
    buffer-scoped Extension hears about GLOBAL changes to the Settings it reads.
    """

    setting: Setting[Any]
    at: Scope


@dataclass(frozen=True, kw_only=True)
class ExtensionEvent(Event):
    extension: str  # Extension.name
    at: Scope


@dataclass(frozen=True, kw_only=True)
class ExtensionAttached(ExtensionEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ExtensionDetached(ExtensionEvent):
    pass


@dataclass(frozen=True, kw_only=True)
class ProvidersChanged(Event):
    """``provider`` was added or withdrawn. ``scope`` is its registration
    Scope's path.
    """

    provider: ProviderRef
    added: bool


@dataclass(frozen=True, kw_only=True)
class ActivityEvent(Event):
    """A run of an Activity (``runtime/activity.py``). ``scope`` is
    ``(activity, GLOBAL)``; ``run`` is the run's ``RunInfo.id``.
    """

    activity: Activity
    run: str


@dataclass(frozen=True, kw_only=True)
class ActivityStarted(ActivityEvent):
    """A run began (``PluginApi.begin``). Its record's ``source`` is the
    actor that began it, its ``cause`` the Command run or Event being
    handled then.
    """


@dataclass(frozen=True, kw_only=True)
class ActivityEnded(ActivityEvent):
    """A run ended, and ``reason`` says why."""

    reason: EndReason
