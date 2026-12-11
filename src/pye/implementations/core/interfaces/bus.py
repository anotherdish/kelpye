"""The event bus behind ``Registrar.emit``/``subscribe`` and ``EventLog``.

The delivery rules are documented in ``pye.interfaces.runtime.events``.
"""

from __future__ import annotations

from typing import Protocol

from pye.interfaces.runtime.events import Callback, Event, EventId, EventLog, Subscription
from pye.interfaces.config.scope import ScopeRef


class EventBus(EventLog, Protocol):
    def publish(self, event: Event, *, source: str, cause: EventId | None = None) -> EventId:
        """Queue the Event. ``cause`` defaults to whatever is being handled at
        the time (tracked in a contextvar). Only the core passes ``source``
        directly; plugins go through ``Registrar.emit``.
        """
        ...

    def subscribe[E: Event](
        self, type: type[E], callback: Callback[E], *, owner: str, within: ScopeRef
    ) -> Subscription:
        """Deliver Events of ``type`` and its subclasses whose ``scope``
        contains ``within``.
        """
        ...

    async def drain(self) -> None:
        """Deliver everything queued, including Events emitted while delivering."""
        ...
