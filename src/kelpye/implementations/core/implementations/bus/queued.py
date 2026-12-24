"""The EventBus: a FIFO queue drained in publish order, plus the event log.
The delivery rules are documented in ``kelpye.interfaces.runtime.events``.

An Event's depth travels with its cause rather than being looked up in the
log: each queued Event carries its depth into its delivery, and ``handling``
puts the depth in the context alongside the cause, so callbacks and the
tasks they start inherit it however long ago the cause left the log. An
explicit ``cause`` that isn't the current one has its depth looked up in a
table as large as the log, which also remembers dropped Events; a cause
that has left it counts as being at the limit.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import count, islice
from typing import Any

from kelpye.implementations.core.interfaces.trace import Tracer
from kelpye.implementations.core.scopes import holds
from kelpye.interfaces.config.scope import AnyOf, Scope, ScopePath, alternatives
from kelpye.interfaces.runtime.events import (
    Callback,
    Event,
    EventId,
    EventRecord,
    SettingChanged,
)

log = logging.getLogger("kelpye.events")

_NULL = nullcontext()

type RunAs = Callable[[Any], AbstractContextManager[None]]
type Spawn = Callable[[Any, Coroutine[Any, Any, None]], object]
type OnDropped = Callable[[Any, int], None]


@dataclass(eq=False, slots=True)
class _Sub:
    seq: int
    type: type[Event]
    callback: Callback[Any]
    owner: Any
    within: tuple[Scope, ...]  # any of them
    bus: QueuedEventBus = field(repr=False)
    active: bool = True

    def cancel(self) -> None:
        if self.active:
            self.active = False
            self.bus._subs.remove(self)


@dataclass(slots=True)
class _Queued:
    record: EventRecord[Event]
    depth: int
    subs_before: int  # the Subscriptions with a lower seq existed at publish
    ctx: object | None  # the publisher's span context


class QueuedEventBus:
    """``max_depth`` and ``max_failures`` may be reassigned when their
    Settings change.

    ``owner`` is any hashable object whose ``str()`` is the owner's name
    (the core passes its owner objects, so failures are counted per owner
    object even when two owners share a display name).

    Optional hooks for the core: ``tracer`` opens an ``event.deliver`` span
    per delivery, parented on the publisher's span; ``run_as(owner)`` wraps
    each callback so it runs as its owner; ``spawn(owner, coro)`` starts an
    async callback's task (default: ``asyncio.create_task``, with the bus
    holding a reference until it finishes); ``on_dropped(owner, failures)``
    is told when an owner's Subscriptions are cancelled for failing, so the
    user can be told.
    """

    def __init__(
        self,
        *,
        max_depth: int,
        max_failures: int,
        log_size: int,
        path_of: Callable[[Scope], ScopePath],
        tracer: Tracer | None = None,
        run_as: RunAs | None = None,
        spawn: Spawn | None = None,
        on_dropped: OnDropped | None = None,
    ) -> None:
        self.max_depth = max_depth
        self.max_failures = max_failures
        self._log_size = log_size
        self._path_of = path_of
        self._tracer = tracer
        self._run_as = run_as
        self._spawn = spawn or self._create_task
        self._on_dropped = on_dropped
        self._ids = count(1)
        self._last_id = 0
        self._log: dict[EventId, EventRecord[Event]] = {}  # oldest first
        self._depths: dict[EventId, int] = {}  # every issued id, dropped ones too, oldest first
        self._queue: deque[_Queued] = deque()
        self._subs: list[_Sub] = []
        self._sub_count = 0
        self._failures: dict[Any, int] = {}
        self._cause: ContextVar[tuple[EventId, int] | None] = ContextVar("kelpye.events.cause", default=None)
        self._draining = False
        self._tasks: set[asyncio.Task[None]] = set()

    # --- EventLog ------------------------------------------------------------

    def recent(self, limit: int = 200) -> Sequence[EventRecord[Event]]:
        return list(islice(reversed(self._log.values()), max(limit, 0)))[::-1]

    def get(self, id: EventId) -> EventRecord[Event] | None:
        return self._log.get(id)

    # --- EventBus ------------------------------------------------------------

    def publish(
        self, event: Event | Callable[[EventId], Event], *, source: str, cause: EventId | None = None
    ) -> EventId:
        if cause is None:
            current = self._cause.get()
            cause, parent_depth = current if current is not None else (None, 0)
        elif not 0 < cause <= self._last_id:
            raise ValueError(f"event id {cause} has not been issued")
        else:
            parent_depth = self._depth_of(cause)
        id = EventId(next(self._ids))
        self._last_id = id
        if not isinstance(event, Event):
            event = event(id)  # an Event that carries its own id, e.g. CommandInvoked
        depth = parent_depth + 1
        self._depths[id] = depth
        if len(self._depths) > self._log_size:
            del self._depths[next(iter(self._depths))]
        if depth > self.max_depth:
            log.warning(
                "dropped %s from %s: its causal chain is deeper than events.max_depth (%d)",
                type(event).__qualname__,
                source,
                self.max_depth,
            )
            return id
        record = EventRecord(id, event, cause, source)
        self._log[id] = record
        if len(self._log) > self._log_size:
            del self._log[next(iter(self._log))]
        ctx = self._tracer.context() if self._tracer is not None else None
        self._queue.append(_Queued(record, depth, self._sub_count, ctx))
        return id

    def _depth_of(self, cause: EventId) -> int:
        current = self._cause.get()
        if current is not None and current[0] == cause:
            return current[1]
        return self._depths.get(cause, self.max_depth)  # forgotten: at the limit, so a loop can't restart

    def current_cause(self) -> EventId | None:
        current = self._cause.get()
        return current[0] if current is not None else None

    def handling(self, id: EventId) -> AbstractContextManager[None]:
        return self._handling(id, self._depth_of(id))

    @contextmanager
    def _handling(self, id: EventId, depth: int) -> Generator[None]:
        token = self._cause.set((id, depth))
        try:
            yield
        finally:
            self._cause.reset(token)

    def subscribe[E: Event](self, type: type[E], callback: Callback[E], *, owner: Any, within: Scope | AnyOf) -> _Sub:
        sub = _Sub(self._sub_count, type, callback, owner, alternatives(within), self)
        self._sub_count += 1
        self._subs.append(sub)
        return sub

    async def drain(self) -> None:
        if self._draining:
            return
        self._draining = True
        try:
            while self._queue:
                self._deliver(self._queue.popleft())
        finally:
            self._draining = False

    # --- delivery ------------------------------------------------------------

    def _deliver(self, item: _Queued) -> None:
        event = item.record.event
        for sub in list(self._subs):
            if sub.seq >= item.subs_before:
                break
            if sub.active and isinstance(event, sub.type) and any(self._matches(event, s) for s in sub.within):
                self._call(sub, item)

    def _matches(self, event: Event, within: Scope) -> bool:
        if holds(within, event.scope):
            return True
        return isinstance(event, SettingChanged) and holds(event.at, self._path_of(within))

    def _call(self, sub: _Sub, item: _Queued) -> None:
        try:
            with self._delivering(sub, item):
                result = sub.callback(item.record)
                if inspect.isawaitable(result):
                    # Started inside the delivery, so the task inherits its cause and span.
                    task = self._spawn(sub.owner, self._finish(sub, result))
                    if inspect.iscoroutine(result) and isinstance(task, asyncio.Future):
                        # Cancelled before it started: close the callback's own coroutine too,
                        # so it isn't reported as never awaited.
                        task.add_done_callback(lambda _, c=result: _close_unstarted(c))
                    return
        except Exception as exc:  # noqa: BLE001 - isolated per subscriber
            self._failed(sub.owner, exc)
        else:
            self._failures.pop(sub.owner, None)

    async def _finish(self, sub: _Sub, awaitable: Awaitable[None]) -> None:
        try:
            await awaitable
        except Exception as exc:  # noqa: BLE001 - isolated per subscriber
            self._failed(sub.owner, exc)
        else:
            self._failures.pop(sub.owner, None)

    @contextmanager
    def _delivering(self, sub: _Sub, item: _Queued) -> Generator[None]:
        record = item.record
        tracer = self._tracer
        with (
            self._handling(record.id, item.depth),
            tracer.resume(item.ctx) if tracer is not None else _NULL,
            self._run_as(sub.owner) if self._run_as is not None else _NULL,
            tracer.span(
                "event.deliver", owner=str(sub.owner), event=record.id, **{"kelpye.event.type": _type_name(record.event)}
            )
            if tracer is not None
            else _NULL,
        ):
            yield

    def _failed(self, owner: Any, exc: Exception) -> None:
        log.warning("an event callback of %s failed", owner, exc_info=exc)
        failures = self._failures.get(owner, 0) + 1
        if failures < self.max_failures:
            self._failures[owner] = failures
            return
        self._failures.pop(owner, None)
        for sub in [s for s in self._subs if s.owner == owner]:
            sub.cancel()
        log.warning("unsubscribed %s after %d consecutive callback failures", owner, failures)
        if self._on_dropped is not None:
            try:
                self._on_dropped(owner, failures)
            except Exception:  # noqa: BLE001 - telling the user must not break delivery
                log.exception("on_dropped hook failed")

    def _create_task(self, owner: Any, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro, name=f"event callback of {owner}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task


def _close_unstarted(coro: Coroutine[Any, Any, Any]) -> None:
    if inspect.getcoroutinestate(coro) == inspect.CORO_CREATED:
        coro.close()


def _type_name(event: Event) -> str:
    cls = type(event)
    return f"{cls.__module__}.{cls.__qualname__}"
