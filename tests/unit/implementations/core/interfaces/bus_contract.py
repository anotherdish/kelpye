"""The contract of ``EventBus`` (core-internal). The delivery rules it pins
down are documented in ``kelpye.interfaces.runtime.events``.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import pytest

from kelpye.implementations.core.interfaces.bus import EventBus
from kelpye.interfaces.config.scope import DEFAULT, USER, ScopeKind, ScopePath, ScopeRef
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import Event, EventId, EventRecord, SettingChanged

security = pytest.mark.security

V = ScopeRef(ScopeKind.VIEW, "v1")
B = ScopeRef(ScopeKind.BUFFER, "b1")
B2 = ScopeRef(ScopeKind.BUFFER, "b2")
W = ScopeRef(ScopeKind.WORKSPACE, "file:///w")
PATHS: dict[ScopeRef, ScopePath] = {
    V: (V, B, W, USER, DEFAULT),
    B: (B, W, USER, DEFAULT),
    B2: (B2, W, USER, DEFAULT),
    W: (W, USER, DEFAULT),
    USER: (USER, DEFAULT),
    DEFAULT: (DEFAULT,),
}
GLOBAL: ScopePath = (USER, DEFAULT)
SETTING = Setting("t.x", int, 0, "A test Setting.")


@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int = 0


@dataclass(frozen=True, kw_only=True)
class Pong(Ping):
    pass


@dataclass(frozen=True, kw_only=True)
class Filler(Event):
    pass


class Fatal(BaseException):
    pass


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def recorder() -> tuple[list[EventRecord[Any]], Callable[[EventRecord[Any]], None]]:
    seen: list[EventRecord[Any]] = []
    return seen, seen.append


class EventBusContract(ABC):
    @abstractmethod
    def make(
        self,
        *,
        max_depth: int = 32,
        max_failures: int = 5,
        log_size: int = 1000,
        path_of: Callable[[ScopeRef], ScopePath] = PATHS.__getitem__,
    ) -> EventBus: ...

    # --- queueing and order ----------------------------------------------------

    def test_publish_does_not_call_callbacks(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        assert seen == []

    def test_drain_delivers_in_publish_order(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=USER)
        for n in range(3):
            bus.publish(Ping(scope=GLOBAL, n=n), source="core")
        run(bus.drain())
        assert [r.event.n for r in seen] == [0, 1, 2]

    def test_events_emitted_during_drain_are_delivered_fifo_same_drain(self) -> None:
        bus = self.make()
        order: list[int] = []

        def cb(r: EventRecord[Ping]) -> None:
            order.append(r.event.n)
            if r.event.n == 1:
                bus.publish(Ping(scope=GLOBAL, n=2), source="p")

        bus.subscribe(Ping, cb, owner="p", within=USER)
        bus.publish(Ping(scope=GLOBAL, n=1), source="core")
        bus.publish(Ping(scope=GLOBAL, n=10), source="core")
        run(bus.drain())
        assert order == [1, 10, 2]

    def test_ids_strictly_increase(self) -> None:
        bus = self.make()
        ids = [bus.publish(Ping(scope=GLOBAL), source="core") for _ in range(5)]
        assert ids == sorted(ids) and len(set(ids)) == 5

    def test_record_fields(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=USER)
        event = Ping(scope=GLOBAL, n=7)
        id = bus.publish(event, source="plug")
        run(bus.drain())
        assert [(r.id, r.event, r.cause, r.source) for r in seen] == [(id, event, None, "plug")]

    # --- matching ----------------------------------------------------------------

    def test_subclass_delivery(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=USER)
        bus.publish(Pong(scope=GLOBAL), source="core")
        run(bus.drain())
        assert len(seen) == 1 and isinstance(seen[0].event, Pong)

    def test_within_matches_on_path_membership(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=B)
        bus.publish(Ping(scope=PATHS[V], n=1), source="core")
        bus.publish(Ping(scope=PATHS[B], n=2), source="core")
        bus.publish(Ping(scope=PATHS[W], n=3), source="core")
        run(bus.drain())
        assert [r.event.n for r in seen] == [1, 2]

    def test_within_user_receives_everything(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        bus.subscribe(Ping, cb, owner="p", within=USER)
        for path in (PATHS[V], PATHS[B2], PATHS[W], GLOBAL):
            bus.publish(Ping(scope=path), source="core")
        run(bus.drain())
        assert len(seen) == 4

    def test_within_does_not_receive_sibling_or_parent_scope_events(self) -> None:
        bus = self.make()
        in_b, cb_b = recorder()
        in_v, cb_v = recorder()
        bus.subscribe(Ping, cb_b, owner="p", within=B)
        bus.subscribe(Ping, cb_v, owner="p", within=V)
        bus.publish(Ping(scope=PATHS[B2]), source="core")
        bus.publish(Ping(scope=PATHS[B]), source="core")
        run(bus.drain())
        assert len(in_b) == 1 and in_v == []

    def test_setting_changed_reaches_subscribers_below_at(self) -> None:
        bus = self.make()
        in_v, cb = recorder()
        bus.subscribe(SettingChanged, cb, owner="p", within=V)
        bus.publish(SettingChanged(scope=GLOBAL, setting=SETTING, at=USER), source="core")
        bus.publish(SettingChanged(scope=PATHS[B], setting=SETTING, at=B), source="core")
        run(bus.drain())
        assert [r.event.at for r in in_v] == [USER, B]

    def test_setting_changed_not_delivered_to_sibling_scopes(self) -> None:
        bus = self.make()
        in_b, cb = recorder()
        bus.subscribe(SettingChanged, cb, owner="p", within=B)
        bus.publish(SettingChanged(scope=PATHS[B2], setting=SETTING, at=B2), source="core")
        run(bus.drain())
        assert in_b == []

    def test_within_path_looked_up_at_delivery(self) -> None:
        paths = dict(PATHS)
        bus = self.make(path_of=lambda ref: paths[ref])
        seen, cb = recorder()
        bus.subscribe(SettingChanged, cb, owner="p", within=B)
        paths[B] = (B, USER, DEFAULT)  # the Buffer left the Workspace
        bus.publish(SettingChanged(scope=PATHS[W], setting=SETTING, at=W), source="core")
        run(bus.drain())
        assert seen == []

    # --- order and subscription lifecycle ------------------------------------

    def test_sync_callbacks_in_subscription_order_across_types(self) -> None:
        bus = self.make()
        order: list[str] = []
        bus.subscribe(Ping, lambda r: order.append("a"), owner="p", within=USER)
        bus.subscribe(Event, lambda r: order.append("b"), owner="q", within=USER)
        bus.subscribe(Pong, lambda r: order.append("c"), owner="p", within=USER)
        bus.publish(Pong(scope=GLOBAL), source="core")
        run(bus.drain())
        assert order == ["a", "b", "c"]

    def test_cancel_stops_delivery_immediately_even_mid_event(self) -> None:
        bus = self.make()
        seen, cb = recorder()
        second = None

        def first(r: EventRecord[Ping]) -> None:
            assert second is not None
            second.cancel()

        bus.subscribe(Ping, first, owner="p", within=USER)
        second = bus.subscribe(Ping, cb, owner="q", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        run(bus.drain())
        assert seen == []

    def test_cancel_twice_noop(self) -> None:
        bus = self.make()
        sub = bus.subscribe(Ping, lambda r: None, owner="p", within=USER)
        sub.cancel()
        sub.cancel()

    def test_subscribe_during_drain_gets_only_later_events(self) -> None:
        bus = self.make()
        late, late_cb = recorder()

        def cb(r: EventRecord[Ping]) -> None:
            if r.event.n == 1:
                bus.subscribe(Ping, late_cb, owner="q", within=USER)
                bus.publish(Ping(scope=GLOBAL, n=2), source="p")

        bus.subscribe(Ping, cb, owner="p", within=USER)
        bus.publish(Ping(scope=GLOBAL, n=1), source="core")
        run(bus.drain())
        assert [r.event.n for r in late] == [2]

    # --- cause ---------------------------------------------------------------------

    def test_cause_defaults_to_event_being_handled(self) -> None:
        bus = self.make()
        seen, rec = recorder()

        def cb(r: EventRecord[Ping]) -> None:
            if not isinstance(r.event, Pong):
                bus.publish(Pong(scope=GLOBAL), source="p")

        bus.subscribe(Ping, cb, owner="p", within=USER)
        bus.subscribe(Pong, rec, owner="q", within=USER)
        first = bus.publish(Ping(scope=GLOBAL), source="core")
        run(bus.drain())
        assert [r.cause for r in seen] == [first]

    def test_cause_none_outside_handling(self) -> None:
        bus = self.make()
        id = bus.publish(Ping(scope=GLOBAL), source="core")
        record = bus.get(id)
        assert record is not None and record.cause is None

    def test_cause_from_handling_context(self) -> None:
        bus = self.make()
        invoked = bus.publish(Ping(scope=GLOBAL), source="core")
        with bus.handling(invoked):
            id = bus.publish(Ping(scope=GLOBAL), source="p")
        after = bus.publish(Ping(scope=GLOBAL), source="p")
        assert bus.get(id).cause == invoked  # type: ignore[union-attr]
        assert bus.get(after).cause is None  # type: ignore[union-attr]

    def test_explicit_cause_overrides(self) -> None:
        bus = self.make()
        a = bus.publish(Ping(scope=GLOBAL), source="core")
        b = bus.publish(Ping(scope=GLOBAL), source="core")
        with bus.handling(a):
            c = bus.publish(Ping(scope=GLOBAL), source="core", cause=b)
        assert bus.get(c).cause == b  # type: ignore[union-attr]

    def test_explicit_cause_unissued_raises(self) -> None:
        bus = self.make()
        with pytest.raises(ValueError):
            bus.publish(Ping(scope=GLOBAL), source="core", cause=EventId(10_000))

    # --- depth -----------------------------------------------------------------------

    @security
    def test_depth_limit_drops_beyond_max_and_reports(self, caplog: pytest.LogCaptureFixture) -> None:
        bus = self.make(max_depth=3)
        seen: list[int] = []

        def cb(r: EventRecord[Ping]) -> None:
            seen.append(r.event.n)
            bus.publish(Ping(scope=GLOBAL, n=r.event.n + 1), source="loop")

        bus.subscribe(Ping, cb, owner="loop", within=USER)
        bus.publish(Ping(scope=GLOBAL, n=1), source="core")
        with caplog.at_level(logging.WARNING, logger="kelpye.events"):
            run(bus.drain())
        assert seen == [1, 2, 3]
        assert any(r.name == "kelpye.events" and "loop" in r.getMessage() for r in caplog.records)

    def test_dropped_event_not_logged_but_gets_fresh_id(self) -> None:
        bus = self.make(max_depth=1)
        first = bus.publish(Ping(scope=GLOBAL), source="core")
        dropped = bus.publish(Ping(scope=GLOBAL), source="core", cause=first)
        assert dropped > first and bus.get(dropped) is None

    @security
    def test_depth_survives_the_cause_leaving_the_log(self) -> None:
        # Each callback pushes its cause out of the log before publishing;
        # the depth must still grow, or the loop never ends.
        bus = self.make(max_depth=5, log_size=2)
        seen: list[int] = []
        evicted: list[bool] = []

        def cb(r: EventRecord[Ping]) -> None:
            seen.append(r.event.n)
            if len(seen) > 20:
                return  # a broken limit fails the test rather than hanging it
            for _ in range(3):
                bus.publish(Filler(scope=GLOBAL), source="filler")
            evicted.append(bus.get(r.id) is None)
            bus.publish(Ping(scope=GLOBAL, n=r.event.n + 1), source="loop")

        bus.subscribe(Ping, cb, owner="loop", within=USER)
        bus.publish(Ping(scope=GLOBAL, n=1), source="core")
        run(asyncio.wait_for(bus.drain(), timeout=5))
        assert seen == [1, 2, 3, 4, 5]
        assert all(evicted[:-1])  # the last level's Fillers are over the limit, so not logged

    @security
    def test_depth_is_inherited_by_an_async_callbacks_task(self) -> None:
        bus = self.make(max_depth=4, log_size=2)
        seen: list[int] = []

        async def cb(r: EventRecord[Ping]) -> None:
            seen.append(r.event.n)
            if len(seen) > 20:
                return
            await asyncio.sleep(0)
            for _ in range(3):
                bus.publish(Filler(scope=GLOBAL), source="filler")
            bus.publish(Ping(scope=GLOBAL, n=r.event.n + 1), source="loop")

        async def go() -> None:
            bus.subscribe(Ping, cb, owner="loop", within=USER)
            bus.publish(Ping(scope=GLOBAL, n=1), source="core")
            for _ in range(50):
                await bus.drain()
                await asyncio.sleep(0.001)

        run(asyncio.wait_for(go(), timeout=5))
        assert seen == [1, 2, 3, 4]

    @security
    def test_handling_a_dropped_event_drops_what_it_causes(self) -> None:
        bus = self.make(max_depth=1)
        first = bus.publish(Ping(scope=GLOBAL), source="core")
        dropped = bus.publish(Ping(scope=GLOBAL), source="core", cause=first)
        with bus.handling(dropped):
            after = bus.publish(Ping(scope=GLOBAL), source="core")
        assert bus.get(after) is None

    @security
    def test_infinite_ping_pong_terminates(self) -> None:
        bus = self.make(max_depth=50)
        bus.subscribe(Ping, lambda r: bus.publish(Pong(scope=GLOBAL), source="a"), owner="a", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        run(asyncio.wait_for(bus.drain(), timeout=5))

    # --- failures --------------------------------------------------------------------

    def test_callback_exception_isolated_and_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        bus = self.make()
        seen, cb = recorder()

        def boom(r: EventRecord[Ping]) -> None:
            raise RuntimeError("boom")

        bus.subscribe(Ping, boom, owner="bad", within=USER)
        bus.subscribe(Ping, cb, owner="good", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        with caplog.at_level(logging.WARNING):
            run(bus.drain())
        assert len(seen) == 1
        assert any("bad" in r.getMessage() for r in caplog.records)

    @security
    def test_base_exception_not_swallowed(self) -> None:
        bus = self.make()

        def fatal(r: EventRecord[Ping]) -> None:
            raise Fatal

        bus.subscribe(Ping, fatal, owner="p", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        with pytest.raises(Fatal):
            run(bus.drain())

    def _failing(self, bus: EventBus, owner: str, fail: Callable[[int], bool]) -> list[int]:
        calls: list[int] = []

        def cb(r: EventRecord[Ping]) -> None:
            calls.append(r.event.n)
            if fail(r.event.n):
                raise RuntimeError("fail")

        bus.subscribe(Ping, cb, owner=owner, within=USER)
        return calls

    def _send(self, bus: EventBus, *ns: int) -> None:
        for n in ns:
            bus.publish(Ping(scope=GLOBAL, n=n), source="core")
            run(bus.drain())

    @security
    def test_owner_detached_after_max_consecutive_failures(self) -> None:
        bus = self.make(max_failures=2)
        calls = self._failing(bus, "p", lambda n: True)
        self._send(bus, 1, 2, 3)
        assert calls == [1, 2]

    def test_success_resets_failure_count(self) -> None:
        bus = self.make(max_failures=2)
        calls = self._failing(bus, "p", lambda n: n != 2)
        self._send(bus, 1, 2, 3, 4)
        assert calls == [1, 2, 3, 4]

    def test_failures_counted_across_an_owners_callbacks(self) -> None:
        bus = self.make(max_failures=2)
        a = self._failing(bus, "p", lambda n: True)
        b = self._failing(bus, "p", lambda n: True)
        self._send(bus, 1, 2)
        assert a == [1] and b == [1]  # both failures on event 1 reach the limit

    def test_detach_is_per_owner(self) -> None:
        bus = self.make(max_failures=1)
        self._failing(bus, "bad", lambda n: True)
        good = self._failing(bus, "good", lambda n: False)
        self._send(bus, 1, 2)
        assert good == [1, 2]

    def test_owner_can_resubscribe_after_detach(self) -> None:
        bus = self.make(max_failures=1)
        self._failing(bus, "p", lambda n: True)
        self._send(bus, 1)
        again = self._failing(bus, "p", lambda n: False)
        self._send(bus, 2)
        assert again == [2]

    # --- async callbacks -------------------------------------------------------------

    def test_async_callback_started_not_awaited_by_drain(self) -> None:
        bus = self.make()
        started = []

        async def cb(r: EventRecord[Ping]) -> None:
            started.append(r.event.n)
            await asyncio.Event().wait()

        async def scenario() -> None:
            bus.subscribe(Ping, cb, owner="p", within=USER)
            bus.publish(Ping(scope=GLOBAL, n=1), source="core")
            await asyncio.wait_for(bus.drain(), timeout=1)
            for _ in range(5):
                await asyncio.sleep(0)

        run(scenario())
        assert started == [1]

    def test_async_callback_emits_with_its_event_as_cause(self) -> None:
        bus = self.make()
        emitted: list[EventId] = []

        async def cb(r: EventRecord[Ping]) -> None:
            if not isinstance(r.event, Pong):
                await asyncio.sleep(0)
                emitted.append(bus.publish(Pong(scope=GLOBAL), source="p"))

        async def scenario() -> EventId:
            bus.subscribe(Ping, cb, owner="p", within=USER)
            first = bus.publish(Ping(scope=GLOBAL), source="core")
            await bus.drain()
            for _ in range(10):
                await asyncio.sleep(0)
            return first

        first = run(scenario())
        assert len(emitted) == 1 and bus.get(emitted[0]).cause == first  # type: ignore[union-attr]

    def test_async_failure_counts(self) -> None:
        bus = self.make(max_failures=1)
        later: list[int] = []

        async def boom(r: EventRecord[Ping]) -> None:
            raise RuntimeError("boom")

        async def scenario() -> None:
            bus.subscribe(Ping, boom, owner="p", within=USER)
            bus.subscribe(Ping, lambda r: later.append(r.event.n) if r.event.n > 1 else None, owner="p", within=USER)
            bus.publish(Ping(scope=GLOBAL, n=1), source="core")
            await bus.drain()
            for _ in range(10):
                await asyncio.sleep(0)
            bus.publish(Ping(scope=GLOBAL, n=2), source="core")
            await bus.drain()

        run(scenario())
        assert later == []

    # --- event log ---------------------------------------------------------------------

    def test_log_records_at_publish_newest_last(self) -> None:
        bus = self.make()
        ids = [bus.publish(Ping(scope=GLOBAL, n=n), source="core") for n in range(3)]
        assert [r.id for r in bus.recent()] == ids

    def test_recent_limit(self) -> None:
        bus = self.make()
        ids = [bus.publish(Ping(scope=GLOBAL), source="core") for _ in range(5)]
        assert [r.id for r in bus.recent(2)] == ids[-2:]

    def test_get_after_eviction_none(self) -> None:
        bus = self.make(log_size=2)
        ids = [bus.publish(Ping(scope=GLOBAL), source="core") for _ in range(3)]
        assert bus.get(ids[0]) is None and bus.get(ids[2]) is not None
