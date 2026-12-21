"""``ClientAttached`` and ``ClientDetached`` (runtime/events.py,
ui/client.py ``Core.attach`` and ``Session.close``).
"""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.events import (
    ClientAttached,
    ClientDetached,
    ClientEvent,
    EventRecord,
    ViewClosed,
    ViewCreated,
    ViewFocused,
)
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.view import Direction, Flex
from tests.unit.interfaces.harness import HELLO, agent, async_test, clients_core, core, logged, tooled
from tests.unit.interfaces.ui.ui_helpers import client, until


@async_test
async def test_client_attached_comes_after_the_first_views_created_and_focused() -> None:
    async with core() as (api, _):
        c = client(api)
        records = api.events.recent(limit=10**6)
        [attached] = [i for i, r in enumerate(records) if isinstance(r.event, ClientAttached)]
        event = records[attached].event
        assert isinstance(event, ClientAttached)
        assert (event.client, event.name, event.scope) == (c.client_id, HELLO.client_name, GLOBAL_PATH)
        first = c.layout.views()[0].id
        created = next(i for i, r in enumerate(records) if isinstance(r.event, ViewCreated) and r.event.view == first)
        focused = next(i for i, r in enumerate(records) if isinstance(r.event, ViewFocused) and r.event.view == first)
        assert created < focused < attached


@async_test
async def test_a_client_attached_subscriber_shapes_the_layout_before_the_first_frame() -> None:
    seen: list[tuple[int, bool]] = []
    opened: list[Any] = []

    def setup(api: UserApi) -> None:
        def on_attached(rec: EventRecord[ClientAttached]) -> None:
            [c] = [c for c in api.clients() if c.client_id == rec.event.client]
            seen.append((len(c.layout.views()), c.frame is None))
            bar = api.buffers.create("t-bar", listed=False)
            opened.append(c.layout.open(bar, side=Direction.UP, size=Flex.fixed(1), focus=False).id)

        api.subscribe(ClientAttached, on_attached)

    async with core(setup) as (api, d):
        assert d is not None
        assert seen == [(1, True)]
        await until(lambda: d.frame is not None)
        assert d.view_frame(opened[0]) is not None
        assert client(api).layout.active.id != opened[0]


@async_test
async def test_client_detached_comes_after_its_views_closed() -> None:
    async with core() as (api, _):
        session = await clients_core(api).attach(HELLO)
        await until(lambda: len([r for r in logged(api, ClientAttached)]) == 2)
        cid = logged(api, ClientAttached)[-1].event.client
        views = [v.id for c in api.clients() if c.client_id == cid for v in c.layout.views()]
        await session.close()
        await until(lambda: any(r.event.client == cid for r in logged(api, ClientDetached)))
        records = api.events.recent(limit=10**6)
        detached = next(i for i, r in enumerate(records)
                        if isinstance(r.event, ClientDetached) and r.event.client == cid)
        closed = [i for i, r in enumerate(records) if isinstance(r.event, ViewClosed) and r.event.view in views]
        assert closed and max(closed) < detached
        event = records[detached].event
        assert isinstance(event, ClientDetached) and event.scope == GLOBAL_PATH and event.reason == "closed"


@async_test
async def test_client_detached_from_client_context_detach_says_detached() -> None:
    async with core() as (api, _):
        c = client(api)
        c.detach("bye")
        await until(lambda: any(r.event.client == c.client_id for r in logged(api, ClientDetached)))
        [event] = [r.event for r in logged(api, ClientDetached) if r.event.client == c.client_id]
        assert event.reason == "detached"


@async_test
async def test_agent_sessions_publish_no_client_events() -> None:
    async with core(tooled) as (api, d):
        assert d is not None
        before = len(logged(api, ClientEvent))
        channel = await agent(api, d)
        await channel.close()
        assert len(logged(api, ClientEvent)) == before
