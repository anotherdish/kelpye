import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from kelpye.implementations.core.implementations.bus.queued import QueuedEventBus
from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.interfaces.config.scope import ScopePath, ScopeRef
from kelpye.interfaces.runtime.events import EventRecord
from tests.unit.implementations.core.interfaces.bus_contract import (
    GLOBAL,
    PATHS,
    USER,
    EventBusContract,
    Ping,
)


class TestQueuedEventBus(EventBusContract):
    def make(
        self,
        *,
        max_depth: int = 32,
        max_failures: int = 5,
        log_size: int = 1000,
        path_of: Callable[[ScopeRef], ScopePath] = PATHS.__getitem__,
    ) -> QueuedEventBus:
        return QueuedEventBus(max_depth=max_depth, max_failures=max_failures, log_size=log_size, path_of=path_of)


# --- the core's hooks ------------------------------------------------------------


def test_run_as_and_spawn_hooks() -> None:
    running: list[str] = []
    spawned: list[str] = []

    @contextmanager
    def run_as(owner: str) -> Iterator[None]:
        running.append(owner)
        yield

    def spawn(owner: str, coro: object) -> None:
        spawned.append(owner)
        asyncio.get_running_loop().create_task(coro)  # type: ignore[arg-type]

    async def on_ping(r: EventRecord[Ping]) -> None:
        pass

    async def scenario() -> None:
        bus = QueuedEventBus(
            max_depth=8, max_failures=5, log_size=10, path_of=PATHS.__getitem__, run_as=run_as, spawn=spawn
        )
        bus.subscribe(Ping, lambda r: None, owner="a", within=USER)
        bus.subscribe(Ping, on_ping, owner="b", within=USER)
        bus.publish(Ping(scope=GLOBAL), source="core")
        await bus.drain()
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert running == ["a", "b"] and spawned == ["b"]


def test_delivery_spans_are_parented_on_the_publisher() -> None:
    tracer = OtelTracer()
    bus = QueuedEventBus(max_depth=8, max_failures=5, log_size=10, path_of=PATHS.__getitem__, tracer=tracer)
    bus.subscribe(Ping, lambda r: None, owner="p", within=USER)
    tracer.start()
    with tracer.span("command"):
        id = bus.publish(Ping(scope=GLOBAL), source="core")
    asyncio.run(bus.drain())
    [root] = tracer.turns()
    [delivery] = tracer.for_event(id)
    assert root.name == "command" and delivery.parent == root.id and delivery.owner == "p"
    assert ("kelpye.event.type", f"{Ping.__module__}.{Ping.__qualname__}") in delivery.attrs
