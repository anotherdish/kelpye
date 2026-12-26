"""``ClientContext.submit`` (runtime/command.py): queueing a Command run as
a Client's input, attributed to the current actor.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Annotated, Any

import pytest

from kelpye.interfaces.runtime.command import Ask, CommandContext, PendingArg
from kelpye.interfaces.runtime.events import CommandInvoked
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Key
from kelpye.interfaces.ui.embed import Asset, EmbedInstance, EmbedKind, Page
from kelpye.interfaces.ui.keymap import KeyBind, Pending, parse_keys
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    async_test,
    clients_core,
    cmd,
    core,
    editing,
    logged,
    register,
    view,
)
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals


def key(spec: str) -> Key:
    [chord] = parse_keys(spec)
    return Key(chord, chord.key if chord.printable else None)


class Log:
    """Commands that record their runs, registered by ``setup``."""

    def __init__(self) -> None:
        self.order: list[str] = []
        self.counts: list[int] = []
        self.names: list[str] = []


def setup_with(log: Log) -> Any:
    def setup(api: UserApi) -> None:
        editing(api)
        for name in ("x", "y"):
            register(api, lambda name=name: log.order.append(name), f"t-{name}")
        register(api, lambda: 42, "t-answer")

        def t_fail() -> None:
            raise ValueError("no luck")

        register(api, t_fail, "t-fail")

        def t_take(count: Annotated[int, PendingArg()] = 1) -> None:
            log.counts.append(count)

        register(api, t_take, "t-take")

        def t_greet(name: Annotated[str, Ask("Name: ")]) -> str:
            log.names.append(name)
            return name

        register(api, t_greet, "t-greet")

    return setup


def driver(d: Driver | None) -> Driver:
    assert d is not None
    return d


# --- queueing -----------------------------------------------------------------------


@async_test
async def test_submit_runs_the_command_as_input() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, _):
        await client(api).submit("t-x")
        assert log.order == ["x"]
        [run] = [r for r in logged(api, CommandInvoked) if r.event.command == "t-x"]
        assert run.source == "user"


@async_test
async def test_submit_queues_after_input_already_waiting() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, d):
        d = driver(d)

        async def macro(ctx: CommandContext) -> None:
            await ctx.keyboard.feed("x")
            await ctx.submit("t-y")
            log.order.append("macro")

        t_macro = register(api, macro, "t-macro")
        api.keymap.bind(KeyBind("m", t_macro))
        api.keymap.bind(KeyBind("x", cmd("t-x")))
        api.keymap.bind(KeyBind("z", cmd("t-x")))
        await d.session.send(key("m"))
        await d.send(key("z"))
        assert log.order == ["macro", "x", "y", "x"]


@async_test
async def test_submit_passes_args() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, _):
        future = await client(api).submit("t-greet", {"name": "ann"})
        assert future.result() == "ann" and log.names == ["ann"]


@async_test
async def test_submit_returns_at_once_inside_a_run_from_this_clients_input() -> None:
    log = Log()
    seen: list[bool] = []
    async with core(setup_with(log)) as (api, d):
        d = driver(d)

        async def outer(ctx: CommandContext) -> None:
            future = await ctx.submit("t-x")
            seen.append(future.done())
            log.order.append("outer")

        t_outer = register(api, outer, "t-outer")
        api.keymap.bind(KeyBind("o", t_outer))
        await d.press("o")
        await d.press("C-g")  # a later input: everything before it is handled
        assert seen == [False] and log.order == ["outer", "x"]


# --- the Future -----------------------------------------------------------------------


@async_test
async def test_the_future_has_the_runs_result() -> None:
    async with core(setup_with(Log())) as (api, _):
        future = await client(api).submit("t-answer")
        assert future.result() == 42


@async_test
async def test_the_future_has_the_runs_exception() -> None:
    async with core(setup_with(Log())) as (api, _):
        future = await client(api).submit("t-fail")
        error = future.exception()
        assert isinstance(error, ValueError) and "no luck" in str(error)


@async_test
async def test_the_future_stays_pending_while_the_run_waits_for_the_user() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, d):
        d = driver(d)
        future = await client(api).submit("t-greet")
        assert not future.done() and client(api).prompt.active is not None
        await d.type("bob")
        await d.press("RET")
        assert await asyncio.wait_for(future, 5) == "bob"


@async_test
async def test_the_future_is_cancelled_if_the_run_was() -> None:
    async with core(setup_with(Log())) as (api, d):
        d = driver(d)
        future = await client(api).submit("t-greet")
        await d.press("C-g")
        await until(future.done)
        assert future.cancelled()


# --- the actor ------------------------------------------------------------------------


@async_test
async def test_an_ask_is_labelled_with_the_actors_owner_label() -> None:
    async with core(setup_with(Log())) as (api, d):
        d = driver(d)
        helper = api.child("helper", label="Helper")
        with helper.acting():
            future = await client(api).submit("t-greet")
        active = client(api).prompt.active
        assert active is not None and active.owner_label == "Helper"
        await d.press("C-g")
        await until(future.done)


@async_test
async def test_the_run_is_attributed_to_the_actor() -> None:
    async with core(setup_with(Log())) as (api, _):
        helper = api.child("helper", label="Helper")
        with helper.acting():
            await client(api).submit("t-x")
        [run] = [r for r in logged(api, CommandInvoked) if r.event.command == "t-x"]
        assert run.source == "user:helper"


@async_test
async def test_pending_arguments_are_taken_from_the_same_actor() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, _):
        helper = api.child("helper", label="Helper")
        with helper.acting():
            client(api).keyboard.pend(count=3)
            await client(api).submit("t-take")
        assert log.counts == [3]


@async_test
async def test_another_actors_pending_arguments_are_not_taken_and_are_cleared() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, _):
        client(api).keyboard.pend(count=3)
        helper = api.child("helper", label="Helper")
        with helper.acting():
            await client(api).submit("t-take")
        assert log.counts == [1]
        assert client(api).keyboard.pending == Pending()


# --- refusals -------------------------------------------------------------------------


@async_test
async def test_submit_of_an_unknown_command_raises_key_error() -> None:
    async with core(setup_with(Log())) as (api, _):
        with pytest.raises(KeyError):
            await client(api).submit("t-no-such-command")


@async_test
async def test_submit_for_a_view_of_another_client_raises_value_error() -> None:
    async with core(setup_with(Log())) as (api, _):
        first = client(api)
        other = Driver(await clients_core(api).attach(HELLO))
        try:
            [second] = [c for c in api.clients() if c.client_id != first.client_id]
            with pytest.raises(ValueError):
                await first.submit("t-x", view=second.view)
        finally:
            await other.close()


@pytest.mark.security
@async_test
async def test_an_agent_session_submitting_during_a_secret_prompt_raises_permission_error() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting(), pytest.raises(PermissionError):
            await client(api).submit("t-x")
        assert log.order == []
        client(api).prompt.cancel()
        await task


@async_test
async def test_submit_after_the_client_detaches_raises_runtime_error() -> None:
    async with core(setup_with(Log())) as (api, _):
        c = client(api)
        c.detach("bye")
        await until(lambda: api.active_client() is None)
        with pytest.raises(RuntimeError):
            await c.submit("t-x")


# --- withdrawing, Transient Keymaps and Pass-through ------------------------------------


@async_test
async def test_cancelling_submit_before_its_input_is_handled_withdraws_it() -> None:
    log = Log()
    async with core(setup_with(log)) as (api, d):
        d = driver(d)
        started, gate = asyncio.Event(), asyncio.Event()

        async def busy() -> None:
            started.set()
            await gate.wait()

        t_busy = register(api, busy, "t-busy")
        api.keymap.bind(KeyBind("b", t_busy))
        await d.session.send(key("b"))
        await asyncio.wait_for(started.wait(), 5)
        submit = asyncio.create_task(client(api).submit("t-x"))
        await asyncio.sleep(0.05)
        assert not submit.done()
        submit.cancel()
        gate.set()
        await d.press("C-g")
        assert log.order == []


@async_test
async def test_submit_ends_a_transient_keymap_as_another_key() -> None:
    async with core(setup_with(Log())) as (api, _):
        ended: list[str] = []
        client(api).keyboard.transient(KeyBind("a", cmd("t-y")), on_end=ended.append)
        await client(api).submit("t-x")
        assert ended == ["other-key"]


@async_test
async def test_submit_is_not_dropped_by_pass_through_and_does_not_end_it() -> None:
    log = Log()
    async with core(setup_with(log), hello=EMBEDS) as (api, _):
        v = view(api)
        e = api.embed(Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="page", keys=True))
        v.set_embed(e)
        kb = client(api).keyboard
        kb.pass_through(EmbedInstance(e.id, v.id))
        await client(api).submit("t-x")
        assert log.order == ["x"] and kb.passing_through is not None
