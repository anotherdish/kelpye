"""The event bus behind ``Registrar.emit``/``subscribe`` and ``EventLog``.

The delivery rules are documented in ``kelpye.interfaces.runtime.events``.

An implementation is constructed with what it can't learn from Events:
``max_depth`` and ``max_failures`` (from ``events.max_depth`` and
``events.max_failures``), ``log_size`` (the ring buffer's capacity), and
``path_of``, a ``Callable[[Scope], ScopePath]`` giving a Scope's current
path, which ``subscribe`` matching needs.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Protocol

from kelpye.interfaces.runtime.events import Callback, Event, EventId, EventLog, Subscription
from kelpye.interfaces.config.scope import AnyOf, Scope


class EventBus(EventLog, Protocol):
    def publish(
        self, event: Event | Callable[[EventId], Event], *, source: str, cause: EventId | None = None
    ) -> EventId:
        """Queue the Event and record it in the log. ``event`` may be a
        function of the new id, for an Event that carries its own id
        (``CommandInvoked.invocation``). ``cause`` defaults to
        the id set by the innermost ``handling`` block, if any. Only the core
        passes ``source`` directly; plugins go through ``Registrar.emit``.

        Raises ValueError if ``cause`` is an id not yet issued. An Event over
        the depth limit (see runtime/events.py) isn't queued, logged or
        delivered, but still gets a fresh id. An explicit ``cause`` other
        than the one being handled whose depth the bus no longer knows (it
        remembers as many as the log holds) counts as at the limit.
        """
        ...

    def handling(self, id: EventId) -> AbstractContextManager[None]:
        """Make ``id``, with its depth, the default cause of Events published
        in the enclosed code, and in tasks started inside it. The bus uses
        it around each callback; a command run uses it with its
        ``CommandInvoked``, around the run and its outcome.
        """
        ...

    def current_cause(self) -> EventId | None:
        """The id the innermost ``handling`` block set, if any."""
        ...

    def subscribe[E: Event](
        self, type: type[E], callback: Callback[E], *, owner: Any, within: Scope | AnyOf
    ) -> Subscription:
        """``owner`` is hashable and its ``str()`` is the owner's name;
        failures are counted per ``owner``. Deliver Events of ``type`` and its subclasses whose ``scope``
        contains ``within``. A ``SettingChanged`` is also delivered when its
        ``at`` is on ``within``'s path. That path is looked up with
        ``path_of`` when each Event is delivered.
        """
        ...

    async def drain(self) -> None:
        """Deliver everything queued, including Events published while
        delivering. Called while a drain is running, it returns at once.
        """
        ...
