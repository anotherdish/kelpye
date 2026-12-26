"""An Agent Session's Event Feed (runtime/agent.py ``EventFeed``), read
through an AgentTool's ``ToolContext.feed``.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import ClassVar

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.core_settings import AGENT_FEED_SIZE
from kelpye.interfaces.runtime.agent import AgentTool, AgentToolCalled, FeedPage, ToolContext
from kelpye.interfaces.runtime.events import CommandInvoked, Event, EventId, KeyInput, KeyPending
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import AgentChannel, JsonObject, ToolResult
from kelpye.interfaces.ui.keymap import KeyBind
from tests.unit.interfaces.harness import (
    Driver,
    agent,
    allow_agents,
    async_test,
    cmd,
    core,
    register,
    session_owner,
    tooled,
)


@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int = 0


class FeedTool(AgentTool):
    """``read`` or ``wait`` on the session's Feed; keeps what it got.
    ``wait`` waits after this call's own ``AgentToolCalled`` unless
    ``since`` is given.
    """

    name: ClassVar[str] = "agent-t-feed"
    description: ClassVar[str] = "Read the Event Feed."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {
            "op": {"type": "string", "enum": ["read", "wait"]},
            "since": {"type": "integer"},
            "timeout": {"type": "number"},
        },
        "required": ["op"],
        "additionalProperties": False,
    }
    got: ClassVar[list[FeedPage | Exception]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        since = args.get("since")
        try:
            if args["op"] == "read":
                page = ctx.feed.read(None if since is None else EventId(int(since)))  # type: ignore[arg-type]
            else:
                after = ctx.cause if since is None else EventId(int(since))  # type: ignore[arg-type]
                page = await ctx.feed.wait(after, float(args.get("timeout", 5.0)))  # type: ignore[arg-type]
        except Exception as e:
            FeedTool.got.append(e)
            raise
        FeedTool.got.append(page)
        return ToolResult.json(None)


def setup(api: UserApi) -> None:
    tooled(api)
    allow_agents(api)
    api.register_extension(FeedTool)
    api.values.set(AGENT_FEED_SIZE, 100)
    register(api, lambda: None, "t-mark")

    def t_burst(n: int) -> None:
        for i in range(n):
            api.emit(Ping(scope=GLOBAL_PATH, n=i))

    register(api, t_burst, "t-burst")


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    FeedTool.got = []
    return await agent(api, d)


async def read(channel: AgentChannel, since: EventId | None = None) -> FeedPage:
    args: dict[str, int | str] = {"op": "read"}
    if since is not None:
        args["since"] = since
    await channel.call("agent-t-feed", args)
    page = FeedTool.got[-1]
    assert isinstance(page, FeedPage)
    return page


def commands(page: FeedPage) -> list[str]:
    return [r.event.command for r in page.records if isinstance(r.event, CommandInvoked)]


# --- reading ----------------------------------------------------------------------


@async_test
async def test_read_returns_records_oldest_first_with_the_newest_as_cursor() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        await api.commands.run("t-mark")
        page = await read(channel)
        ids = [r.id for r in page.records]
        assert ids == sorted(ids) and page.cursor == ids[-1]
        assert "t-mark" in commands(page) and page.dropped == 0


@async_test
async def test_read_since_a_cursor_returns_only_later_records() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        await api.commands.run("t-mark")
        first = await read(channel)
        await api.commands.run("t-burst", n=1)
        second = await read(channel, first.cursor)
        assert all(r.id > first.cursor for r in second.records)
        assert "t-burst" in commands(second) and "t-mark" not in commands(second)


@async_test
async def test_the_feed_holds_only_events_since_the_session_attached() -> None:
    async with core(setup) as (api, d):
        await api.commands.run("t-mark")
        channel = await attached(api, d)
        assert "t-mark" not in commands(await read(channel))


# --- the bound ------------------------------------------------------------------------


@async_test
async def test_the_feed_holds_at_most_feed_size_records() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        await api.commands.run("t-burst", n=150)
        assert len((await read(channel)).records) == 100


@async_test
async def test_dropped_counts_the_records_after_the_cursor_that_left_the_feed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        first = await read(channel)
        await api.commands.run("t-burst", n=150)
        second = await read(channel, first.cursor)
        owner = await session_owner(api, channel)
        published = [
            r for r in api.events.recent(limit=10**6)
            if first.cursor < r.id <= second.cursor
            and not isinstance(r.event, (KeyInput, KeyPending))
            and not (isinstance(r.event, AgentToolCalled) and r.source == owner)
        ]
        assert len(second.records) == 100
        assert second.dropped + len(second.records) == len(published)


# --- redaction ------------------------------------------------------------------------


@async_test
async def test_raw_keys_are_left_out_and_command_keys_are_emptied() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        api.keymap.bind(KeyBind("C-c m", cmd("t-mark")))
        await d.press("C-c m")
        page = await read(channel)
        assert not any(isinstance(r.event, (KeyInput, KeyPending)) for r in page.records)
        [run] = [r.event for r in page.records if isinstance(r.event, CommandInvoked) and r.event.command == "t-mark"]
        assert run.keys == ()


# --- waiting --------------------------------------------------------------------------


@async_test
async def test_wait_returns_at_the_first_new_record() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        call = asyncio.create_task(channel.call("agent-t-feed", {"op": "wait", "timeout": 8}))
        await asyncio.sleep(0.2)
        assert not call.done()
        started = time.monotonic()
        await api.commands.run("t-mark")
        await asyncio.wait_for(call, 5)
        page = FeedTool.got[-1]
        assert isinstance(page, FeedPage) and "t-mark" in commands(page)
        assert time.monotonic() - started < 4


@async_test
async def test_wait_returns_at_the_timeout_without_new_records() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        started = time.monotonic()
        await channel.call("agent-t-feed", {"op": "wait", "timeout": 0.3})
        page = FeedTool.got[-1]
        assert isinstance(page, FeedPage) and page.records == ()
        assert time.monotonic() - started >= 0.3


@async_test
async def test_wait_with_a_negative_timeout_raises_value_error() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        result = await channel.call("agent-t-feed", {"op": "wait", "timeout": -1})
        assert result.is_error and isinstance(FeedTool.got[-1], ValueError)
