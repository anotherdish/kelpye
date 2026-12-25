"""Interface contract for Registrar and PluginApi services: Events, Scopes,
Services, tasks and ownership (runtime/extension.py, runtime/service.py).
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable
from dataclasses import dataclass
from abc import ABC, abstractmethod
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, Provenance, directory
from kelpye.interfaces.config.settings import Setting
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.events import (
    BufferCreated,
    BufferEvent,
    BufferSaved,
    CommandCompleted,
    CommandInvoked,
    Event,
    EventId,
    EventRecord,
    SettingChanged,
    ViewFocused,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.keymap import KeyBind, Unbound, parse_keys
from kelpye.interfaces.ui.view import ViewId
from tests.unit.interfaces.harness import async_test, cmd, core, logged, register



@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int = 0


@dataclass(frozen=True, kw_only=True)
class Poke(BufferEvent):
    pass


class Greeter(ABC):
    @abstractmethod
    def greet(self) -> str: ...


@dataclass
class Hello(Greeter):
    word: str

    def greet(self) -> str:
        return self.word


KEY = Greeter

_step = itertools.count()


async def drained(api: PluginApi, fn: Callable[[], Any]) -> Any:
    """Run ``fn`` as a command, so the Events it publishes have been
    delivered to sync callbacks when this returns (``Commands.run``).
    """
    return await api.commands.run(register(api, lambda: fn(), f"t-step-{next(_step)}"))


def plugin(plugin_name: str, activate: Callable[[PluginApi], None]) -> type[Plugin]:
    class P(Plugin):
        name: ClassVar[str] = plugin_name

        def activate(self, api: PluginApi) -> None:
            activate(api)

    return P


# --- identity --------------------------------------------------------------------


@async_test
async def test_user_api_is_the_user_owner_at_user_scope() -> None:
    async with core(attach=False) as (api, _):
        assert api.owner == "user"
        assert api.scopes == (GLOBAL,)


@async_test
async def test_at_is_same_owner_at_another_scope() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        r = api.in_scope(b)
        assert r.owner == "user"
        assert r.scopes == (b.scope,)
        assert api.in_scope(b.scope).scopes == (b.scope,)  # a Scope names itself


@async_test
async def test_at_a_location_is_that_directorys_scope() -> None:
    async with core(attach=False) as (api, _):
        assert api.in_scope(Location(LOCAL, PurePosixPath("/a/b"))).scopes == (directory(LOCAL, "/a/b"),)


@async_test
async def test_at_target_that_isnt_open_raises() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        ref = b.scope
        api.buffers.close(b)
        with pytest.raises(ValueError):
            api.in_scope(ref)


@async_test
async def test_at_a_host_root_works_before_it_connects() -> None:
    from pathlib import PurePosixPath

    from kelpye.interfaces.config.scope import directory
    from kelpye.interfaces.hosts.location import HostId, Location

    setting: Setting[int] = Setting("t.per-host", int, 1, "a per-Host value", read_at="buffer")
    here = Location(LOCAL, PurePosixPath("/x"))

    def setup(api: UserApi) -> None:  # runs before anything has connected the local Host
        api.declare_setting(setting)
        api.in_scope(directory(LOCAL)).values.set(setting, 2)
        api.in_scope(directory(HostId("t-unconfigured"))).values.set(setting, 3)  # directory Scopes are always open

    async with core(setup, attach=False) as (api, _):
        assert api.settings.get(setting, here) == 2
        await api.host(LOCAL)
        assert api.settings.get(setting, here) == 2


@async_test
async def test_at_registrations_go_away_when_target_closes() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        api.in_scope(b).keymap.bind(KeyBind("C-c a", cmd("t-a")))
        api.buffers.close(b)
        assert isinstance(api.keys.resolve(parse_keys("C-c a"), b), Unbound)


# --- events --------------------------------------------------------------------------


@async_test
async def test_subscribe_receives_events_in_scope_only() -> None:
    async with core(attach=False) as (api, _):
        b1, b2 = api.buffers.create("b1"), api.buffers.create("b2")
        heard: list[BufferId] = []
        api.in_scope(b1).subscribe(Poke, lambda r: heard.append(r.event.buffer))

        def emit_both() -> None:
            api.emit(Poke(scope=b2.scope_path, buffer=b2.id))
            api.emit(Poke(scope=b1.scope_path, buffer=b1.id))

        await drained(api, emit_both)
        assert heard == [b1.id]


@async_test
async def test_user_scope_subscription_hears_every_event() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        heard: list[Event] = []
        api.subscribe(Event, lambda r: heard.append(r.event))
        await drained(api, lambda: api.emit(Poke(scope=b.scope_path, buffer=b.id)))
        assert any(isinstance(e, Poke) for e in heard)


@async_test
async def test_cancelled_subscription_hears_nothing() -> None:
    async with core(attach=False) as (api, _):
        heard: list[Ping] = []
        sub = api.subscribe(Ping, lambda r: heard.append(r.event))
        sub.cancel()
        sub.cancel()
        await drained(api, lambda: api.emit(Ping(scope=GLOBAL_PATH)))
        assert heard == []


@async_test
async def test_emit_never_runs_callbacks_inline() -> None:
    async with core(attach=False) as (api, _):
        heard: list[Ping] = []
        api.subscribe(Ping, lambda r: heard.append(r.event))

        def emit_and_look() -> int:
            api.emit(Ping(scope=GLOBAL_PATH))
            return len(heard)

        assert await drained(api, emit_and_look) == 0
        assert len(heard) == 1


@async_test
async def test_emit_source_is_owner_and_cause_is_running_command() -> None:
    async with core(attach=False) as (api, _):
        await drained(api, lambda: api.emit(Ping(scope=GLOBAL_PATH, n=7)))
        [ping] = [r for r in logged(api, Ping) if r.event.n == 7]
        assert ping.source == "user"
        invoked = api.events.get(ping.cause)  # type: ignore[arg-type]
        assert invoked is not None and isinstance(invoked.event, CommandInvoked)


X = Location(LOCAL, PurePosixPath("/x"))


class FakeSaved(BufferSaved):
    pass


CORE_FACTS: list[Event] = [
    BufferSaved(scope=GLOBAL_PATH, buffer=BufferId("b"), location=X),
    FakeSaved(scope=GLOBAL_PATH, buffer=BufferId("b"), location=X),
    CommandCompleted(scope=GLOBAL_PATH, command="save", invocation=EventId(1)),
    ViewFocused(scope=GLOBAL_PATH, view=ViewId("v")),
    SettingChanged(scope=GLOBAL_PATH, setting=Setting("t.x", int, 0, "", read_at="global"), at=GLOBAL),
]


@pytest.mark.security
@pytest.mark.parametrize("event", CORE_FACTS, ids=lambda e: type(e).__name__)
@async_test
async def test_emit_of_core_fact_raises(event: Event) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.emit(event)
        assert not any(r.event is event for r in api.events.recent(limit=10**6))


# --- services ----------------------------------------------------------------------


@async_test
async def test_service_closest_provider_wins() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        everywhere, here = Hello("everywhere"), Hello("here")
        api.provide(KEY, everywhere)
        api.in_scope(b).provide(KEY, here)
        assert api.service(KEY) is everywhere
        assert api.service(KEY, b) is here
        assert api.in_scope(b).service(KEY) is everywhere  # None is GLOBAL, whatever the Registrar's Scope
        assert api.in_scope(b).provenance(KEY) == api.provenance(KEY, None)


@async_test
async def test_newest_provider_wins_and_previous_returns() -> None:
    async with core(attach=False) as (api, _):
        first, second = Hello("1"), Hello("2")
        api.provide(KEY, first)
        c = api.child("c")
        c.provide(KEY, second)
        assert api.service(KEY) is second
        c.close()
        assert api.service(KEY) is first


@async_test
async def test_service_unavailable() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ServiceUnavailable):
            api.service(KEY)
        assert api.provenance(KEY) is None


@async_test
async def test_provenance_reports_who_provides() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        api.provide(KEY, Hello("x"))
        assert api.provenance(KEY) == Provenance("user", GLOBAL)
        assert api.provenance(KEY, b) == Provenance("user", GLOBAL)


class Concrete:
    def greet(self) -> str:
        return "x"


class NoAbstractMethods(ABC):
    pass


@pytest.mark.parametrize("interface", ["user.greeter", Hello, Concrete, NoAbstractMethods])
@async_test
async def test_provide_needs_an_abstract_class(interface: Any) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.provide(interface, Hello("x"))


@async_test
async def test_provide_needs_an_instance_of_the_interface() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.provide(Greeter, Concrete())  # type: ignore[arg-type]


@async_test
async def test_lookup_matches_the_exact_class() -> None:
    class Loud(Greeter, ABC):
        @abstractmethod
        def shout(self) -> str: ...

    class Both(Loud):
        def greet(self) -> str:
            return "hi"

        def shout(self) -> str:
            return "HI"

    async with core(attach=False) as (api, _):
        api.provide(Loud, Both())
        with pytest.raises(ServiceUnavailable):
            api.service(Greeter)


@async_test
async def test_lookup_needs_a_class() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.service("user.greeter")  # type: ignore[arg-type]


@async_test
async def test_service_unavailable_names_the_interface() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ServiceUnavailable, match=r"tests\..*Greeter") as e:
            api.service(Greeter)
        assert e.value.interface is Greeter


@async_test
async def test_any_plugin_may_provide_a_shared_interface() -> None:
    p = plugin("p", lambda papi: papi.provide(Greeter, Hello("p")))
    async with core(lambda api: api.enable(p), attach=False) as (api, _):
        api.provide(Greeter, Hello("user"))
        assert api.service(Greeter).greet() == "user"
        assert api.provenance(Greeter) == Provenance("user", GLOBAL)


@pytest.mark.security
@async_test
async def test_service_call_runs_as_caller() -> None:
    made: dict[str, Buffer] = {}

    class Impl(Greeter):
        def __init__(self, papi: PluginApi) -> None:
            self.papi = papi

        def greet(self) -> str:
            made["b"] = self.papi.buffers.create("made")
            self.papi.emit(Ping(scope=GLOBAL_PATH, n=42))
            return "hi"

    p = plugin("p", lambda papi: papi.provide(Greeter, Impl(papi)))
    async with core(lambda api: api.enable(p), attach=False) as (api, _):
        await drained(api, lambda: api.service(Greeter).greet())
        assert made["b"].owner == "user"
        [ping] = [r for r in logged(api, Ping) if r.event.n == 42]
        assert ping.source == "user"


@async_test
async def test_service_gone_when_provider_unloads() -> None:
    p = plugin("p", lambda papi: papi.provide(Greeter, Hello("x")))
    async with core(lambda api: api.enable(p), attach=False) as (api, _):
        api.disable(p)
        with pytest.raises(ServiceUnavailable):
            api.service(Greeter)


# --- ownership of what code creates --------------------------------------------------------


@async_test
async def test_buffers_created_in_a_callback_are_owned_by_the_subscriber() -> None:
    made: list[Buffer] = []
    p = plugin("p", lambda papi: papi.subscribe(Ping, lambda r: made.append(papi.buffers.create("x"))))
    async with core(lambda api: api.enable(p), attach=False) as (api, _):
        await drained(api, lambda: api.emit(Ping(scope=GLOBAL_PATH)))
        assert [b.owner for b in made] == ["p"]
        api.disable(p)
        assert api.buffers.get(made[0].id) is None


@async_test
async def test_spawned_task_cancelled_when_owner_goes_away() -> None:
    async with core(attach=False) as (api, _):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def forever() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        c = api.child("c")
        c.spawn_task(forever(), name="forever")
        await started.wait()
        c.close()
        await asyncio.wait_for(cancelled.wait(), 1)


@async_test
async def test_spawned_task_failure_does_not_propagate() -> None:
    async with core(attach=False) as (api, _):
        done = asyncio.Event()

        async def boom() -> None:
            raise RuntimeError("boom")

        async def fine() -> None:
            done.set()

        api.spawn_task(boom(), name="boom")
        api.spawn_task(fine(), name="fine")
        await asyncio.wait_for(done.wait(), 1)
        await asyncio.sleep(0)


@async_test
async def test_callback_record_is_an_event_record() -> None:
    async with core(attach=False) as (api, _):
        got: list[EventRecord[Ping]] = []
        api.subscribe(Ping, got.append)
        await drained(api, lambda: api.emit(Ping(scope=GLOBAL_PATH, n=1)))
        [rec] = got
        assert rec.event == Ping(scope=GLOBAL_PATH, n=1)
        assert api.events.get(rec.id) == rec


# --- as_owner ----------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_as_owner_owns_what_it_creates_but_keeps_who_acts() -> None:
    held: list[PluginApi] = []
    async with core(lambda api: api.enable(plugin("t-serving", held.append)), attach=False) as (api, _):
        caller = api.child("t-caller")
        with caller.acting(), held[0].as_owner():
            b = api.buffers.create("*t-served*")
        assert b.owner == "t-serving"
        [created] = [r for r in api.events.recent(limit=1000) if isinstance(r.event, BufferCreated) and r.event.buffer == b.id]
        assert created.source == caller.owner
