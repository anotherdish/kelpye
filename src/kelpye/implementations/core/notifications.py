"""Notifications (``ui/notification.py``): the core's history, timers,
acknowledgement and presenter.

``Notifications`` holds the state; ``NotificationsView`` is the
``Registrar.notifications`` facade, acting as the actor of each call (else
as the facade's owner). Input, Frames and detaching reach it through
``input``, ``shown`` and ``detached``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import replace
from itertools import count
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner, actor
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.notification import (
    MAX_BODY_BYTES,
    MAX_KEY,
    MAX_LIVE_PER_OWNER,
    NOTIFICATION_TIMEOUTS,
    NOTIFICATIONS_HISTORY_BYTES,
    NOTIFICATIONS_HISTORY_SIZE,
    Ack,
    AckReason,
    Body,
    Level,
    Notification,
    NotificationAcknowledged,
    NotificationId,
    Notified,
)
from kelpye.interfaces.ui.style import StyledRun

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

OWNER_LABEL = "owner-label"
SETTINGS = (NOTIFICATIONS_HISTORY_SIZE, NOTIFICATIONS_HISTORY_BYTES, *NOTIFICATION_TIMEOUTS.values())

user_input: ContextVar[bool] = ContextVar("kelpye.user_input", default=False)
"""Set while input the user typed or clicked is handled (``Session._handle``):
the user Owner acting then acknowledges as ``USER``."""

_LISTED = (Level.WARNING, Level.ERROR)


def _bytes(n: Notification) -> int:
    return len(n.text.encode("utf-8", "surrogatepass"))


def shown_to(n: Notification, client: ClientId) -> bool:
    return n.client is None or n.client == client


class Notifications:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._ids = count(1)
        self._kept: dict[NotificationId, Notification] = {}  # oldest first
        self._owners: dict[NotificationId, Owner] = {}
        self._bytes = 0
        self._timers: dict[NotificationId, asyncio.Task[None]] = {}
        self._presenter: Owner | None = None
        self._load: list[tuple[str, str]] | None = None

    # --- raising ---------------------------------------------------------------------

    def notify(self, owner: Owner, body: Body, level: Level = Level.INFO, *, title: str | None = None,
               key: str | None = None, ack: Ack | None = None, client: ClientId | None = None) -> Notification:
        if not isinstance(level, Level):
            raise TypeError(f"level must be a Level, not {type(level).__name__}")
        if ack is not None and not isinstance(ack, Ack):
            raise TypeError(f"ack must be an Ack, not {type(ack).__name__}")
        runs = (StyledRun(body),) if isinstance(body, str) else tuple(body)
        if not all(isinstance(r, StyledRun) for r in runs):
            raise TypeError("body must be a str or a sequence of StyledRun")
        runs = tuple(StyledRun(r.text, tuple(f for f in r.faces if f != OWNER_LABEL)) for r in runs)
        if sum(len(r.text.encode("utf-8", "surrogatepass")) for r in runs) > MAX_BODY_BYTES:
            raise ValueError(f"body is over {MAX_BODY_BYTES} bytes; put longer content in a Buffer")
        if title is not None and ("\n" in title or "\r" in title):
            raise ValueError("title can't hold a line break")
        if key is not None and not 0 < len(key) <= MAX_KEY:
            raise ValueError(f"key must be 1 to {MAX_KEY} characters")
        if ack is None:
            ack = (Ack.MANUAL if level is Level.ERROR
                   else Ack.TRANSIENT if client is not None and level in (Level.INFO, Level.SUCCESS) else Ack.TIMED)
        if ack is Ack.TRANSIENT and client is None:
            raise ValueError("a TRANSIENT notification needs a client")
        if client is not None and self.core.clients.get(client) is None:
            raise KeyError(client)
        id = NotificationId(next(self._ids))
        with self.core.tracer.span("notification.raise", owner=owner.name, **{"kelpye.notification": id}):
            n = Notification(id, level, runs, ack, owner.name, title=title, key=key, client=client,
                             label=owner.label, cause=self.core.bus.current_cause())
            mine = [m for m in self._kept.values() if m.source == owner.name and m.acknowledged is None]
            if key is not None:
                for m in mine:
                    if m.key == key:
                        self._acknowledge(m, AckReason.REPLACED, owner.name)
                mine = [m for m in mine if m.key != key]
            for m in mine[:max(0, len(mine) + 1 - MAX_LIVE_PER_OWNER)]:
                self._acknowledge(m, AckReason.REPLACED, owner.name)
            self._kept[id] = n
            self._owners[id] = owner
            self._bytes += _bytes(n)
            self._trim()
            if self._load is not None and level in _LISTED:
                self._load.append((owner.plugin, n.text))
            self.core.publish(Notified(scope=GLOBAL_PATH, notification=n), source=owner.name)
        return n

    def _trim(self) -> None:
        size = self.core.settings.get(NOTIFICATIONS_HISTORY_SIZE)
        most = self.core.settings.get(NOTIFICATIONS_HISTORY_BYTES)
        while len(self._kept) > 1 and (len(self._kept) > size or self._bytes > most):
            oldest = next(iter(self._kept))
            n = self._kept.pop(oldest)
            self._owners.pop(oldest, None)
            self._bytes -= _bytes(n)
            timer = self._timers.pop(oldest, None)
            if timer is not None:
                timer.cancel()

    # --- reading -----------------------------------------------------------------------

    def history(self, *, live: bool = False, client: ClientId | None = None) -> list[Notification]:
        return [n for n in self._kept.values()
                if (not live or n.acknowledged is None) and (client is None or shown_to(n, client))]

    def get(self, id: NotificationId) -> Notification | None:
        return self._kept.get(id)

    # --- acknowledging -----------------------------------------------------------------

    def as_user(self, who: Owner) -> bool:
        """``who`` acting now is input the user typed or clicked."""
        return who.is_user and user_input.get()

    def may_acknowledge(self, who: Owner, n: Notification) -> bool:
        if self.as_user(who):
            return True
        owner = self._owners.get(n.id)
        return n.source == who.name or (owner is not None and owner.within(who))

    def acknowledge(self, who: Owner, id: NotificationId) -> bool:
        n = self._kept.get(id)
        if n is None or n.acknowledged is not None:
            return False
        if not self.may_acknowledge(who, n):
            raise PermissionError(f"{who.name} can't acknowledge {n.source}'s notification {id}")
        self._acknowledge(n, AckReason.USER if self.as_user(who) else AckReason.COMMAND, who.name)
        return True

    def _acknowledge(self, n: Notification, reason: AckReason, source: str) -> None:
        with self.core.tracer.span("notification.acknowledge", owner=source, **{"kelpye.notification": n.id}):
            done = replace(n, acknowledged=reason)
            self._kept[n.id] = done
            timer = self._timers.pop(n.id, None)
            if timer is not None:
                timer.cancel()
            self.core.publish(NotificationAcknowledged(scope=GLOBAL_PATH, notification=done), source=source)

    def input(self, client: ClientState) -> None:
        """``client`` had input, other than a mouse release or input to a secret prompt."""
        for n in self.history(live=True):
            if n.ack is Ack.TRANSIENT and n.client == client.id:
                self._acknowledge(n, AckReason.INPUT, "core")

    def shown(self, client: ClientState) -> None:
        """A Frame for ``client`` was built: start the timers of the TIMED ones it shows."""
        for n in self.history(live=True, client=client.id):
            if n.ack is Ack.TIMED and n.id not in self._timers:
                seconds = self.core.settings.get(NOTIFICATION_TIMEOUTS[n.level])
                self._timers[n.id] = self.core.spawn_detached(self._expire(n.id, seconds),
                                                              name=f"notification {n.id} timer")

    async def _expire(self, id: NotificationId, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._timers.pop(id, None)
        n = self._kept.get(id)
        if n is not None and n.acknowledged is None:
            self._acknowledge(n, AckReason.TIMEOUT, "core")

    def detached(self, client: ClientState) -> None:
        for n in self.history(live=True):
            if n.client == client.id:
                self._acknowledge(n, AckReason.CLIENT_GONE, "core")

    # --- the Echo Area and the presenter -----------------------------------------------

    def echo(self, client: ClientId) -> Notification | None:
        """What ``client``'s Echo Area shows when no prompt is active."""
        live = self.history(live=True, client=client)
        transient = [n for n in live if n.ack is Ack.TRANSIENT]
        if transient:
            return transient[-1]
        if self._presenter is None and live:
            return live[-1]
        return None

    def present(self, owner: Owner) -> _Presenting:
        if self._presenter is not None:
            raise RuntimeError(f"{self._presenter.plugin} already presents notifications")
        self._presenter = owner
        presenting = _Presenting(self, owner)
        presenting.untrack = owner.track(presenting.cancel)
        self.core.invalidate()
        return presenting

    def _release(self, owner: Owner) -> None:
        if self._presenter is owner:
            self._presenter = None
            self.core.invalidate()

    # --- loads (the Init Report) ------------------------------------------------------

    def begin_load(self) -> None:
        """From now until ``end_load``, WARNING and ERROR ones are listed by Plugin."""
        self._load = []

    def end_load(self) -> tuple[tuple[str, str], ...]:
        listed, self._load = self._load, None
        return tuple(listed or ())


class _Presenting:
    """``PluginApi.present_notifications``'s Subscription."""

    def __init__(self, notifications: Notifications, owner: Owner) -> None:
        self._notifications = notifications
        self._owner = owner
        self.untrack: Callable[[], None] | None = None

    def cancel(self) -> None:
        self._notifications._release(self._owner)
        if self.untrack is not None:
            self.untrack()


class NotificationsView:
    """``Registrar.notifications``: every call acts as the actor, else as ``owner``."""

    def __init__(self, core: Core, owner: Owner) -> None:
        self._core = core
        self._owner = owner

    def _who(self) -> Owner:
        return actor() or self._owner

    def notify(self, body: Body, level: Level = Level.INFO, *, title: str | None = None, key: str | None = None,
               ack: Ack | None = None, client: ClientId | None = None) -> Notification:
        return self._core.notifications.notify(self._who(), body, level, title=title, key=key, ack=ack,
                                               client=client)

    def history(self, *, live: bool = False, client: ClientId | None = None) -> Sequence[Notification]:
        return self._core.notifications.history(live=live, client=client)

    def get(self, id: NotificationId) -> Notification | None:
        return self._core.notifications.get(id)

    def acknowledge(self, id: NotificationId) -> bool:
        return self._core.notifications.acknowledge(self._who(), id)
