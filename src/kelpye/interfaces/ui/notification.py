"""Notifications: things the user should see, from the core, Plugins and
Agent Sessions, with a history that says who raised each and why.

The core owns them: it keeps the history, runs the timers, and decides
when each is acknowledged. How a live notification is drawn belongs to the
presenting Plugin (``PluginApi.present_notifications``; the bundled
``notify`` Plugin draws toasts).

Ownership. Every ``Notifications`` method acts as the actor of the call
(``runtime/extension.py``): when an Agent Session runs a Plugin's Command
that raises one, the notification is the Agent Session's. Its name is
``source`` and its Owner Label ``label``, never taken from the arguments,
and a face named ``owner-label`` is stripped from ``body``, so a
notification can't pass as another owner's. Wherever it is drawn, its
``origin`` is drawn by the core in the ``owner-label`` face: in the Echo
Area for ``TIMED`` and ``MANUAL`` ones and for labelled owners' ``TRANSIENT``
ones, and by a presenter through ``decoration.OriginLabel``. ``key`` belongs to the actor's
name, so a reloaded Plugin's notification replaces its earlier one.

``Ack`` says what acknowledges a notification, and so where it shows:

- ``TRANSIENT``: the target Client's next input, other than a mouse
  button's release. Input to a secret prompt acknowledges nothing; the
  first input after it does. Needs a ``client``.
- ``TIMED``: ``NOTIFICATION_TIMEOUTS[level]`` seconds after a Client first
  shows it.
- ``MANUAL``: only ``Notifications.acknowledge``.

Any of them is also acknowledged by ``acknowledge``, by a newer one from
the same owner with the same ``key``, by the owner going over
``MAX_LIVE_PER_OWNER`` (its oldest live one; both ``REPLACED``), and by its
target Client detaching (``CLIENT_GONE``). Acknowledging is once, for
every Client. ``ack`` None picks: ``MANUAL`` for ``ERROR``; ``TRANSIENT``
for ``INFO`` and ``SUCCESS`` with a ``client``; ``TIMED`` otherwise.

A Client's Echo Area shows, first that applies: its active prompt; its
newest live ``TRANSIENT``; with no presenting Plugin, its newest live
other one, prefixed with its level. A ``TRANSIENT`` hidden by a prompt shows
again when the prompt closes, unless input acknowledged it.

A ``WARNING`` or ``ERROR`` raised during a load (startup or
``reload-config``, until its Init Report is built) is shown as usual and
also listed in that Init Report under the raising owner's Plugin.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, NewType, Protocol

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import Event, EventId
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.style import StyledRun

NotificationId = NewType("NotificationId", int)
"""Increases with every notification within a process. Never reused."""

MAX_BODY_BYTES = 256 * 1024
"""The largest ``body`` (UTF-8, all runs' text) the core accepts. Cutting
for display is the presenter's choice; longer content belongs in a Buffer.
"""

MAX_KEY = 200
"""The most characters in a ``key``."""

MAX_LIVE_PER_OWNER = 20


class Level(Enum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class Ack(Enum):
    TRANSIENT = "transient"
    TIMED = "timed"
    MANUAL = "manual"


class AckReason(Enum):
    TIMEOUT = "timeout"  # a TIMED one's time ran out
    INPUT = "input"  # a TRANSIENT one's Client had input
    USER = "user"  # acknowledge() from input the user typed or clicked
    COMMAND = "command"  # acknowledge() by its own owner, from any other actor
    REPLACED = "replaced"  # by its owner: same key, or over MAX_LIVE_PER_OWNER
    CLIENT_GONE = "client-gone"  # its target Client detached


type Body = str | Sequence[StyledRun]


@dataclass(frozen=True, slots=True)
class Notification:
    """One notification as raised, plus whether it has been acknowledged.

    ``label`` is None for the core and unlabelled owners. ``cause`` is the
    Event being handled when it was raised (often a ``CommandInvoked``).
    ``client`` None means every attached Client, including ones that attach
    while it is live.
    """

    id: NotificationId
    level: Level
    body: tuple[StyledRun, ...]
    ack: Ack
    source: str
    title: str | None = None
    key: str | None = None
    client: ClientId | None = None
    label: str | None = None
    cause: EventId | None = None
    acknowledged: AckReason | None = None

    @property
    def origin(self) -> str:
        """Who raised it, as shown to the user: ``label``, else the Plugin
        whose code raised it (``"core"`` for the core).
        """
        return self.label if self.label is not None else self.source.split(":", 1)[0]

    @property
    def text(self) -> str:
        """``body`` without faces."""
        return "".join(r.text for r in self.body)


@dataclass(frozen=True, kw_only=True)
class NotificationEvent(Event):
    notification: Notification


@dataclass(frozen=True, kw_only=True)
class Notified(NotificationEvent):
    """A notification was raised. ``scope`` is ``GLOBAL_PATH``."""


@dataclass(frozen=True, kw_only=True)
class NotificationAcknowledged(NotificationEvent):
    """A live notification was acknowledged; ``notification.acknowledged``
    says why. Published once per notification, never for input to a secret
    prompt. ``scope`` is ``GLOBAL_PATH``.
    """


class Notifications(Protocol):
    """Every live and past notification of this process
    (``Registrar.notifications``). See the module doc for ownership.
    """

    def notify(
        self,
        body: Body,
        level: Level = Level.INFO,
        *,
        title: str | None = None,
        key: str | None = None,
        ack: Ack | None = None,
        client: ClientId | None = None,
    ) -> Notification:
        """Raise a notification and publish ``Notified``, after replacing
        the owner's live one with the same ``key`` and, past
        ``MAX_LIVE_PER_OWNER``, its oldest live one.

        Raises ValueError for a ``TRANSIENT`` one with no ``client``, a body
        over ``MAX_BODY_BYTES``, a ``title`` with a line break, or a ``key``
        that is empty or over ``MAX_KEY``; KeyError for a ``client`` that
        isn't attached.
        """
        ...

    def history(self, *, live: bool = False, client: ClientId | None = None) -> Sequence[Notification]:
        """Kept notifications, oldest first: the newest that fit both
        ``NOTIFICATIONS_HISTORY_SIZE`` and ``NOTIFICATIONS_HISTORY_BYTES``,
        in memory only. With ``live``, only those not acknowledged; with
        ``client``, only those shown to it (its own and every-Client ones).
        """
        ...

    def get(self, id: NotificationId) -> Notification | None:
        """None once it has left ``history``."""
        ...

    def acknowledge(self, id: NotificationId) -> bool:
        """Acknowledge a live notification: as ``USER`` when the actor is
        input the user typed or clicked; else as ``COMMAND``, only when its
        ``source`` is the actor or one of the actor's children. False when
        already acknowledged or not in ``history``. Raises PermissionError
        for another owner's notification from an actor that isn't the user.
        """
        ...


def _positive_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("must be a whole number of at least 1")
    return value


def _positive_seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("must be more than 0 seconds")
    return float(value)


NOTIFICATIONS_HISTORY_SIZE: Setting[int] = Setting(
    "notifications.history_size", int, 500,
    "The most notifications kept, live and acknowledged.", read_at="global", validate=_positive_int,
)
NOTIFICATIONS_HISTORY_BYTES: Setting[int] = Setting(
    "notifications.history_bytes", int, 8 * 1024 * 1024,
    "The most body bytes kept across notifications; the oldest go first.", read_at="global", validate=_positive_int,
)
NOTIFICATION_TIMEOUTS: dict[Level, Setting[float]] = {
    level: Setting(f"notifications.timeout.{level.value}", float, seconds,
                   f"Seconds a timed {level.value} notification stays.", read_at="global", validate=_positive_seconds)
    for level, seconds in ((Level.INFO, 4.0), (Level.SUCCESS, 4.0), (Level.WARNING, 8.0), (Level.ERROR, 15.0))
}
