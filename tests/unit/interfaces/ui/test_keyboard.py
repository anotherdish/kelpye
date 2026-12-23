"""Keyboard: Transient Keymaps, read_key, C-g, Pending input, Pass-through,
feed and describe (ui/keymap.py).
"""

from __future__ import annotations

import asyncio
import dataclasses
import struct
import zlib

import pytest

from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.command import CommandContext, Unattended, command
from kelpye.interfaces.runtime.events import CommandFailed, CommandInvoked, KeyInput, KeyPending
from kelpye.interfaces.ui.client import Mouse, MouseKind, TextInput
from kelpye.interfaces.ui.embed import Asset, EmbedInstance, EmbedKind, Image, Page
from kelpye.interfaces.ui.keymap import MAX_FEED, MAX_TRANSIENT_DEPTH, Key, KeyBind, KeyChord, Pending, parse_keys
from kelpye.interfaces.ui.view import ViewId
from tests.unit.interfaces.harness import HELLO, allow_agents, async_test, clients_core, cmd, core, editing, logged, register, view
from tests.unit.interfaces.ui.ui_helpers import client, recorder, start_prompt, until
from kelpye.interfaces.ui.keymap import KeyState

INSERT = KeyState("insert")
NORMAL = KeyState("normal")


def png_1x1() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def page(*, keys: bool) -> Page:
    return Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="page", keys=keys)


# --- Transient Keymaps -----------------------------------------------------------


def chord(spec: str) -> KeyChord:
    return parse_keys(spec)[0]


@async_test
async def test_transient_is_checked_before_keymaps():
    async with core() as (api, d):
        user = recorder(api, "user-a")
        cap = recorder(api, "cap-a")
        api.keymap.bind(KeyBind("a", cmd("user-a")))
        client(api).keyboard.transient(KeyBind("a", cmd("cap-a")))
        await d.press("a")
        assert (len(cap), len(user)) == (1, 0)
        [rec] = [r for r in logged(api, CommandInvoked) if r.event.command == "cap-a"]
        assert rec.event.binding is not None and rec.event.binding.via == "transient"


@async_test
async def test_transient_accepts_keychord_keys():
    async with core() as (api, d):
        cap = recorder(api, "cap-a")
        client(api).keyboard.transient(KeyBind(chord("C-a"), cmd("cap-a")))
        await d.press("C-a")
        assert len(cap) == 1


@async_test
async def test_transient_stays_active_for_keys_it_binds():
    async with core() as (api, d):
        cap = recorder(api, "cap-a")
        client(api).keyboard.transient(KeyBind("a", cmd("cap-a")))
        await d.press("a a")
        assert len(cap) == 2


@async_test
async def test_unhandled_key_ends_transient_and_is_dispatched_normally():
    async with core() as (api, d):
        ended: list[str] = []
        user_b = recorder(api, "user-b")
        user_a = recorder(api, "user-a")
        cap = recorder(api, "cap-a")
        api.keymap.bind(KeyBind("b", cmd("user-b")))
        api.keymap.bind(KeyBind("a", cmd("user-a")))
        client(api).keyboard.transient(KeyBind("a", cmd("cap-a")), on_end=ended.append)
        await d.press("b")
        assert (len(user_b), ended) == (1, ["other-key"])
        await d.press("a")
        assert (len(user_a), len(cap)) == (1, 0)


@async_test
async def test_transient_default_handles_printable_chords_and_text():
    async with core() as (api, d):
        runs = recorder(api, "cap-default")
        client(api).keyboard.transient(default=cmd("cap-default"))
        await d.press("x y")
        await d.send(TextInput("é"))
        await d.send(TextInput("日本"))
        assert [r.text for r in runs] == ["x", "y", "é", "日本"]


@async_test
async def test_transient_default_does_not_handle_non_printable_chords():
    async with core() as (api, d):
        ended: list[str] = []
        runs = recorder(api, "cap-default")
        client(api).keyboard.transient(default=cmd("cap-default"), on_end=ended.append)
        await d.press("C-x")
        assert (runs, ended) == ([], ["other-key"])


@async_test
async def test_text_ends_a_transient_without_default_and_goes_to_keymap_defaults():
    async with core() as (api, d):
        ended: list[str] = []
        runs = recorder(api, "insert")
        api.keymap.set_default(cmd("insert"))
        client(api).keyboard.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        await d.send(TextInput("日本"))
        assert ended == ["other-key"] and [r.text for r in runs] == ["日本"]


@async_test
async def test_bad_transient_bindings_raise():
    async with core() as (api, _):
        kb = client(api).keyboard
        with pytest.raises(ValueError):
            kb.transient(KeyBind("C-c a", cmd("cmd")))  # a Transient Keymap binds single chords
        for keys in ("C-g", chord("C-g")):
            with pytest.raises(ValueError):
                KeyBind(keys, cmd("cmd"))
        with pytest.raises(TypeError):
            kb.transient({"a": "cmd"})  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            kb.transient(label="x" * 33)
        assert kb.describe().transients == ()


@async_test
async def test_transient_depth_is_capped():
    async with core() as (api, _):
        kb = client(api).keyboard
        for _ in range(MAX_TRANSIENT_DEPTH):
            kb.transient(KeyBind("a", cmd("x")))
        with pytest.raises(RuntimeError):
            kb.transient(KeyBind("a", cmd("x")))


@async_test
async def test_newest_transient_is_checked_first():
    async with core() as (api, d):
        one = recorder(api, "one")
        two = recorder(api, "two")
        kb = client(api).keyboard
        kb.transient(KeyBind("a", cmd("one")))
        kb.transient(KeyBind("a", cmd("two")))
        await d.press("a")
        assert (len(one), len(two)) == (0, 1)


@async_test
async def test_key_unhandled_by_newest_transient_goes_to_the_next():
    async with core() as (api, d):
        ended: list[str] = []
        one_b = recorder(api, "one-b")
        recorder(api, "two-a")
        kb = client(api).keyboard
        kb.transient(KeyBind("b", cmd("one-b")), on_end=lambda r: ended.append(f"one:{r}"))
        kb.transient(KeyBind("a", cmd("two-a")), on_end=lambda r: ended.append(f"two:{r}"))
        await d.press("b")
        assert (len(one_b), ended) == (1, ["two:other-key"])


@async_test
async def test_a_once_transient_ends_after_one_use():
    async with core() as (api, d):
        ended: list[str] = []
        runs = recorder(api, "find-char")
        client(api).keyboard.transient(default=cmd("find-char"), once=True, on_end=ended.append)
        await d.press("x y")
        assert [r.text for r in runs] == ["x"] and ended == ["used"]


@async_test
async def test_c_g_can_not_be_bound_and_ends_the_newest_transient():
    async with core() as (api, d):
        ended: list[str] = []
        kb = client(api).keyboard
        kb.transient(KeyBind("a", cmd("x")), on_end=lambda r: ended.append(f"one:{r}"))
        kb.transient(KeyBind("b", cmd("y")), on_end=lambda r: ended.append(f"two:{r}"))
        await d.press("C-g")
        assert ended == ["two:quit"]
        await d.press("C-g")
        assert ended == ["two:quit", "one:quit"]


@async_test
async def test_c_g_ends_a_transient_and_clears_pending_in_one_press_then_cancels_the_prompt():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        ended: list[str] = []
        kb = client(api).keyboard
        kb.pend(count=2)
        kb.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        await d.press("C-g")
        assert ended == ["quit"] and kb.pending == Pending()
        assert client(api).prompt.active is not None
        await d.press("C-g")
        assert await asyncio.wait_for(task, 5) is None


@async_test
async def test_end_calls_on_end_once():
    async with core() as (api, _):
        ended: list[str] = []
        t = client(api).keyboard.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        t.end()
        t.end()
        assert ended == ["ended"]


@async_test
async def test_ended_transient_no_longer_handles_keys():
    async with core() as (api, d):
        runs = recorder(api, "cap-a")
        client(api).keyboard.transient(KeyBind("a", cmd("cap-a"))).end()
        await d.press("a")
        assert runs == []


@async_test
async def test_transient_ends_with_its_owner_and_on_end_runs_as_it():
    async with core() as (api, d):
        ended: list[str] = []
        runs = recorder(api, "cap-a")
        owner = api.child("mode")
        with owner.acting():
            t = client(api).keyboard.transient(KeyBind("a", cmd("cap-a")), label="mode", on_end=ended.append)
        assert t.owner == "user:mode"
        owner.close()
        await d.press("a")
        assert (runs, ended) == ([], ["owner-gone"])


@async_test
async def test_a_failing_on_end_is_logged_not_raised():
    async with core() as (api, d):
        def boom(reason: str) -> None:
            raise RuntimeError("boom")

        client(api).keyboard.transient(KeyBind("a", cmd("x")), on_end=boom)
        await d.press("b")
        assert client(api).keyboard.describe().transients == ()


@async_test
async def test_transient_ends_on_focus_change():
    async with core() as (api, _):
        ended: list[str] = []
        c = client(api)
        other = c.layout.split(view(api), focus=False)
        c.keyboard.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        c.layout.focus(other)
        assert ended == ["focus"]


@async_test
async def test_transient_ends_when_the_client_detaches():
    async with core() as (api, d):
        ended: list[str] = []
        client(api).keyboard.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        await d.close()
        await until(lambda: ended == ["client-gone"])


@async_test
async def test_mouse_keys_use_transient_bindings_and_never_end_one():
    async with core() as (api, d):
        ended: list[str] = []
        clicks = recorder(api, "t-click")
        client(api).keyboard.transient(KeyBind("<mouse-1>", cmd("t-click")), on_end=ended.append)
        await d.send(Mouse(MouseKind.PRESS, 0, 0, button=1))
        await d.send(Mouse(MouseKind.PRESS, 0, 0, button=3))
        assert len(clicks) == 1 and ended == []


# --- read_key ---------------------------------------------------------------------


@async_test
async def test_read_key_consumes_the_next_key():
    async with core() as (api, d):
        user = recorder(api, "user-a")
        api.keymap.bind(KeyBind("a", cmd("user-a")))
        waiting = asyncio.Event()

        @command("t-read")
        async def t_read(ctx: CommandContext) -> Key:
            waiting.set()
            return await ctx.keyboard.read_key()

        api.register_command(t_read)
        task = asyncio.create_task(api.commands.run("t-read"))
        await asyncio.wait_for(waiting.wait(), 5)
        await d.press("a")
        key = await asyncio.wait_for(task, 5)
        assert key.chord == parse_keys("a")[0]
        assert user == []


async def reading(api) -> asyncio.Task:  # type: ignore[no-untyped-def]
    @command("t-read")
    async def t_read(ctx: CommandContext) -> Key:
        return await ctx.keyboard.read_key()

    api.register_command(t_read)
    task = asyncio.create_task(api.commands.run("t-read"))
    await until(lambda: len(client(api).keyboard.describe().transients) == 1)
    return task


@async_test
async def test_read_key_takes_one_code_point_text_as_a_key():
    async with core() as (api, d):
        task = await reading(api)
        await d.send(TextInput("é"))
        assert await asyncio.wait_for(task, 5) == Key(KeyChord("é"), "é")


@async_test
async def test_read_key_lets_mouse_keys_through():
    async with core() as (api, d):
        clicks = recorder(api, "t-click")
        api.keymap.bind(KeyBind("<mouse-1>", cmd("t-click")))
        task = await reading(api)
        await d.send(Mouse(MouseKind.PRESS, 0, 0, button=1))
        assert len(clicks) == 1 and not task.done()
        await d.press("q")
        assert (await asyncio.wait_for(task, 5)).chord == chord("q")


@async_test
async def test_a_double_and_triple_click_are_their_own_mouse_keys():
    async with core() as (api, d):
        single, double, triple = recorder(api, "t-1"), recorder(api, "t-2"), recorder(api, "t-3")
        api.keymap.bind(KeyBind("<mouse-1>", cmd("t-1")))
        api.keymap.bind(KeyBind("<double-mouse-1>", cmd("t-2")))
        api.keymap.bind(KeyBind("<triple-mouse-1>", cmd("t-3")))
        for n in (1, 2, 3):
            await d.send(Mouse(MouseKind.PRESS, 0, 0, button=1, clicks=n))
        assert (len(single), len(double), len(triple)) == (1, 1, 1)
        assert double[0].key is not None and double[0].key.chord.is_mouse


@async_test
async def test_read_key_is_cancelled_by_c_g_and_by_a_focus_change():
    async with core() as (api, d):
        task = await reading(api)
        await d.press("C-g")
        assert await asyncio.wait_for(task, 5) is None
        task = await reading(api)
        c = client(api)
        c.layout.focus(c.layout.split(view(api), focus=False))
        assert await asyncio.wait_for(task, 5) is None
        failed = [r.event for r in logged(api, CommandFailed) if r.event.command == "t-read"]
        assert len(failed) == 2 and all(f.cancelled for f in failed)


async def waiting_for_user(api, answer: asyncio.Future[str]) -> asyncio.Task:  # type: ignore[no-untyped-def]
    began = asyncio.Event()

    @command("t-wait")
    async def t_wait(ctx: CommandContext) -> str:
        began.set()
        return await ctx.wait_for_user(answer)

    api.register_command(t_wait)
    api.keymap.bind(KeyBind("w", t_wait))
    task = asyncio.create_task(began.wait())
    return task


@async_test
async def test_wait_for_user_lets_later_input_through_to_finish_it():
    async with core() as (api, d):
        answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()

        @command("t-answer")
        def t_answer() -> None:
            answer.set_result("yes")

        api.register_command(t_answer)
        api.keymap.bind(KeyBind("a", t_answer))
        began = await waiting_for_user(api, answer)
        await d.press("w")
        await asyncio.wait_for(began, 5)
        await d.press("a")
        assert answer.result() == "yes"


@async_test
async def test_wait_for_user_is_cancelled_by_c_g_and_refused_unattended():
    async with core() as (api, d):
        answer: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        began = await waiting_for_user(api, answer)
        await d.press("w")
        await asyncio.wait_for(began, 5)
        await d.press("C-g")
        await until(lambda: any(r.event.command == "t-wait" and r.event.cancelled for r in logged(api, CommandFailed)))
        with pytest.raises(Unattended):
            await api.commands.run("t-wait", unattended=True)


@async_test
async def test_one_read_key_at_a_time():
    async with core() as (api, d):
        task = await reading(api)
        with pytest.raises(RuntimeError):
            await client(api).keyboard.read_key()
        await d.press("a")
        await asyncio.wait_for(task, 5)


# --- Pending input ----------------------------------------------------------------


@async_test
async def test_a_prefix_cleared_by_a_focus_change_is_published_at_the_old_view():
    async with core() as (api, d):
        api.keymap.bind(KeyBind("C-c a", cmd("x")))
        v = view(api)
        other = client(api).layout.split(v, focus=False)
        await d.press("C-c")
        assert client(api).keyboard.pending.keys == parse_keys("C-c")
        client(api).layout.focus(other)
        last = logged(api, KeyPending)[-1].event
        assert (last.view, last.keys) == (v.id, ())


@async_test
async def test_mouse_keys_never_join_pending_and_an_unbound_one_keeps_it():
    async with core() as (api, d):
        runs = recorder(api, "c-a")
        api.keymap.bind(KeyBind("C-c a", cmd("c-a")))
        await d.press("C-c")
        await d.send(Mouse(MouseKind.PRESS, 0, 0, button=1))
        await d.send(Mouse(MouseKind.RELEASE, 0, 0, button=1))
        assert "undefined" not in d.echo()
        await d.press("a")
        assert len(runs) == 1


@async_test
async def test_pending_is_cleared_by_a_key_state_change_and_a_prompt():
    async with core(editing) as (api, d):
        api.keymap.bind(KeyBind("C-c a", cmd("x")))
        kb = client(api).keyboard
        await d.press("C-c")
        view(api).set_key_state(NORMAL)
        assert kb.pending == Pending()
        kb.pend(count=3)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        assert kb.pending == Pending()
        client(api).prompt.cancel()
        await asyncio.wait_for(task, 5)


@async_test
async def test_an_unbound_key_clears_pending_arguments():
    async with core() as (api, d):
        kb = client(api).keyboard
        kb.pend(count=3)
        await d.press("C-c")
        assert kb.pending == Pending() and "C-c is undefined" in d.echo()


@async_test
async def test_pend_merges_and_publishes_and_only_the_same_view_takes_it():
    async with core() as (api, d):
        runs = recorder(api, "look")
        api.keymap.bind(KeyBind("l", cmd("look")))
        kb = client(api).keyboard
        v = view(api)
        kb.pend(count=3)
        kb.pend(register="a")
        assert dict(kb.pending.args) == {"count": 3, "register": "a"} and kb.pending.view == v.id
        last = logged(api, KeyPending)[-1].event
        assert dict(last.args) == {"count": 3, "register": "a"}
        await d.press("l")
        assert dict(runs[0].pending) == {"count": 3, "register": "a"}
        assert kb.pending == Pending()


@async_test
async def test_a_command_that_pends_again_is_never_seen_with_its_pending_taken():
    async with core() as (api, d):
        @command("count-up")
        def count_up(ctx: CommandContext) -> None:
            ctx.keyboard.pend(count=int(ctx.pending.get("count", 0)) + 1)

        api.register_command(count_up)
        api.keymap.bind(KeyBind("u", count_up))
        kb = client(api).keyboard
        seen: list[dict[str, object]] = []
        api.subscribe(KeyPending, lambda r: seen.append(dict(kb.pending.args)))
        # Deliver Events right after dispatch, as a Frame's drain may, before the run's first step.
        [state] = clients_core(api).clients.all()
        settle, bus = state.settle, clients_core(api).bus

        async def drain_then_settle() -> None:
            await bus.drain()
            await settle()

        state.settle = drain_then_settle  # type: ignore[method-assign]
        await d.press("u u")
        assert dict(kb.pending.args) == {"count": 2}
        assert seen and all(s for s in seen)


@async_test
async def test_pend_validates_and_caps():
    async with core() as (api, _):
        kb = client(api).keyboard
        for bad in ({"count": 1.5}, {"Count": 1}, {"text": "x" * 257}):
            with pytest.raises(ValueError):
                kb.pend(**bad)
        kb.pend(**{f"a{i}": i for i in range(16)})
        with pytest.raises(ValueError):
            kb.pend(extra=1)


@async_test
async def test_keys_from_another_actor_never_complete_a_sequence():
    async with core() as (api, d):
        runs = recorder(api, "c-a")
        api.keymap.bind(KeyBind("C-c a", cmd("c-a")))
        await d.press("C-c")
        helper = api.child("helper", label="Helper")
        with helper.acting():
            await client(api).keyboard.feed("a")
        assert runs == [] and client(api).keyboard.pending == Pending()


# --- feed ---------------------------------------------------------------------------


@async_test
async def test_fed_keys_are_attributed_to_the_feeding_actor():
    async with core() as (api, d):
        runs = recorder(api, "c-a")
        api.keymap.bind(KeyBind("C-c a", cmd("c-a")))
        helper = api.child("helper", label="Helper")
        with helper.acting():
            await client(api).keyboard.feed("C-c a")
        assert len(runs) == 1
        [inv] = [r for r in logged(api, CommandInvoked) if r.event.command == "c-a"]
        assert inv.source == "user:helper"
        assert [r.source for r in logged(api, KeyInput)] == ["user:helper"] * 2


@pytest.mark.security
@async_test
async def test_keys_fed_by_an_agent_session_can_not_reach_the_configuration():
    async with core(allow_agents) as (api, d):
        errors: list[str] = []

        def binder() -> None:
            try:
                api.keymap.bind(KeyBind("z", cmd("x")))
            except ConfigurationRefused:
                errors.append("refused")

        t_binder = register(api, binder, "t-binder")
        api.keymap.bind(KeyBind("C-c b", t_binder))
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            await client(api).keyboard.feed("C-c b")
        assert errors == ["refused"]


@pytest.mark.security
@async_test
async def test_an_agent_session_feeding_keys_during_a_secret_prompt_raises_permission_error():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting(), pytest.raises(PermissionError):
            await client(api).keyboard.feed("x")
        assert str(client(api).prompt.active.view.buffer.text) == ""
        client(api).prompt.cancel()
        await task


@async_test
async def test_keys_fed_from_an_input_run_go_ahead_of_later_input():
    order: list[str] = []
    async with core() as (api, d):
        async def macro(ctx: CommandContext) -> None:
            await ctx.keyboard.feed("x y")
            order.append("macro")

        api.keymap.bind(KeyBind("m", register(api, macro, "t-macro")))
        for k in "xyz":
            api.keymap.bind(KeyBind(k, register(api, lambda k=k: order.append(k), f"t-{k}")))
        await d.session.send(Key(chord("m"), "m"))
        seq = await d.session.send(Key(chord("z"), "z"))
        await d.settle(seq)
        assert order == ["macro", "x", "y", "z"]


@async_test
async def test_fed_keys_are_marked_fed_in_key_input():
    async with core() as (api, d):
        recorder(api, "c-a")
        api.keymap.bind(KeyBind("a", cmd("c-a")))
        await d.press("a")
        await client(api).keyboard.feed("a")
        assert [r.event.fed for r in logged(api, KeyInput)] == [False, True]


@async_test
async def test_an_unbound_fed_key_drops_the_rest_of_the_feed():
    async with core() as (api, d):
        runs = recorder(api, "c-a")
        api.keymap.bind(KeyBind("a", cmd("c-a")))
        await client(api).keyboard.feed("a q a a")
        assert len(runs) == 1


@async_test
async def test_a_failing_run_drops_the_rest_of_the_feed_and_its_outer_feeds():
    order: list[str] = []
    async with core() as (api, d):
        def fail() -> None:
            order.append("fail")
            raise RuntimeError("end of buffer")

        async def macro(ctx: CommandContext) -> None:
            order.append("macro")
            await ctx.keyboard.feed("x f x")

        api.keymap.bind(KeyBind("m", register(api, macro, "t-macro")), KeyBind("f", register(api, fail, "t-fail")),
                        KeyBind("x", register(api, lambda: order.append("x"), "t-x")))
        await client(api).keyboard.feed("m x")  # the inner failure ends the outer feed too
        assert order == ["macro", "x", "fail"]
        await d.press("x")
        assert order[-1] == "x"


@async_test
async def test_a_recursive_macro_ends_at_its_first_failure():
    async with core() as (api, d):
        count = [0]

        async def step(ctx: CommandContext) -> None:
            count[0] += 1
            if count[0] > 5:
                raise RuntimeError("can't move")
            await ctx.keyboard.feed("r")

        t_step = register(api, step, "t-step")
        api.keymap.bind(KeyBind("r", t_step))
        await d.press("r")
        assert count[0] == 6


@async_test
async def test_c_g_drops_queued_fed_keys():
    async with core() as (api, d):
        runs = recorder(api, "c-a")
        api.keymap.bind(KeyBind("a", cmd("c-a")))
        gate, fed = asyncio.Event(), asyncio.Event()

        async def slow(ctx: CommandContext) -> None:
            await ctx.keyboard.feed("a a a")
            fed.set()
            await gate.wait()

        t_slow = register(api, slow, "t-slow")
        api.keymap.bind(KeyBind("s", t_slow))
        await d.session.send(Key(chord("s"), "s"))
        await fed.wait()
        seq = await d.session.send(Key(chord("C-g"), None))
        gate.set()
        await d.settle(seq)
        assert runs == []


@async_test
async def test_feed_refuses_mouse_keys_and_too_many_keys():
    async with core() as (api, _):
        kb = client(api).keyboard
        with pytest.raises(ValueError):
            await kb.feed("<mouse-1>")
        with pytest.raises(ValueError):
            await kb.feed([Key(chord("a"), "a")] * (MAX_FEED + 1))


# --- describe ---------------------------------------------------------------------


@async_test
async def test_describe_merges_transients_state_and_the_pending_prefix():
    async with core() as (api, d):
        api.keymap.bind(KeyBind("C-c a", cmd("c-a")))
        api.keymap.set_default(cmd("insert"))
        api.state_keymap(NORMAL).bind(KeyBind("j", cmd("down")))
        kb = client(api).keyboard
        v = view(api)
        v.set_key_state(NORMAL)
        kb.transient(KeyBind("q", cmd("quit-it")), label="isearch")
        desc = kb.describe()
        assert desc.view == v.id and desc.state == NORMAL
        assert [t.label for t in desc.transients] == ["isearch"]
        assert {c.chord: (c.bound.command if c.bound else None) for c in desc.choices} == {
            chord("q"): "quit-it", chord("j"): "down", chord("C-c"): None}
        assert desc.default is not None and desc.default.command == "insert"
        await d.press("x")  # not bound by the transient, so it ends it
        await d.press("C-c")
        desc = kb.describe()
        assert desc.pending.keys == parse_keys("C-c")
        assert [c.chord for c in desc.choices] == [chord("a")] and desc.default is None
        assert list(kb.where_is("down")) == [parse_keys("j")]


# --- Pass-through validation ----------------------------------------------------


@async_test
async def test_not_passing_through_initially_and_end_is_a_no_op():
    async with core() as (api, _):
        kb = client(api).keyboard
        assert kb.passing_through is None
        kb.end_pass_through()
        assert kb.passing_through is None


@async_test
async def test_pass_through_rejects_an_image():
    async with core() as (api, _):
        v = view(api)
        e = api.embed(Image(png_1x1(), "image/png", "dot"))
        v.set_embed(e)
        with pytest.raises(ValueError):
            client(api).keyboard.pass_through(EmbedInstance(e.id, v.id))


@async_test
async def test_pass_through_rejects_a_page_without_keys():
    async with core() as (api, _):
        v = view(api)
        e = api.embed(page(keys=False))
        v.set_embed(e)
        with pytest.raises(ValueError):
            client(api).keyboard.pass_through(EmbedInstance(e.id, v.id))


@async_test
async def test_pass_through_rejects_an_instance_outside_this_layout():
    async with core() as (api, _):
        e = api.embed(page(keys=True))
        with pytest.raises(ValueError):
            client(api).keyboard.pass_through(EmbedInstance(e.id, ViewId("no-such-view")))


EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals


def embedded_page(api):  # type: ignore[no-untyped-def]
    v = view(api)
    e = api.embed(page(keys=True))
    v.set_embed(e)
    client(api).keyboard.pass_through(EmbedInstance(e.id, v.id))
    return v


@async_test
async def test_pass_through_drops_keys_and_ends_on_an_escape_chord():
    async with core(hello=EMBEDS) as (api, d):
        runs = recorder(api, "user-a")
        api.keymap.bind(KeyBind("a", cmd("user-a")))
        embedded_page(api)
        kb = client(api).keyboard
        await d.press("a")
        assert runs == [] and kb.passing_through is not None
        helper = api.child("helper")
        with helper.acting():
            await kb.feed("C-g")  # fed keys are dropped, escape chords included
        assert kb.passing_through is not None
        await d.press("C-g")
        assert kb.passing_through is None
        await d.press("a")
        assert len(runs) == 1


@async_test
async def test_a_mouse_press_in_the_embeds_view_keeps_pass_through():
    async with core(hello=EMBEDS) as (api, d):
        v = embedded_page(api)
        await d.press("C-x")  # unbound: dropped, and a Frame arrives
        vf = d.view_frame(v.id)
        assert vf is not None
        await d.send(Mouse(MouseKind.PRESS, vf.area.top + 1, vf.area.left + 1, button=1))
        assert client(api).keyboard.passing_through is not None


@async_test
async def test_starting_pass_through_clears_pending_and_ends_transients():
    async with core() as (api, _):
        ended: list[str] = []
        kb = client(api).keyboard
        kb.pend(count=2)
        kb.transient(KeyBind("a", cmd("x")), on_end=ended.append)
        embedded_page(api)
        assert kb.pending == Pending() and ended == ["focus"]


# --- unattended runs ---------------------------------------------------------


@pytest.mark.security
@async_test
async def test_unattended_run_cannot_push_transients_or_read_keys():
    async with core() as (api, _):

        @command("t-transient")
        def t_transient(ctx: CommandContext) -> None:
            ctx.keyboard.transient(KeyBind("a", cmd("x")))

        @command("t-read")
        async def t_read(ctx: CommandContext) -> None:
            await ctx.keyboard.read_key()

        api.register_command(t_transient)
        api.register_command(t_read)
        with pytest.raises(Unattended):
            await api.commands.run("t-transient", unattended=True)
        with pytest.raises(Unattended):
            await api.commands.run("t-read", unattended=True)


@async_test
async def test_transient_bindings_carry_args_and_are_described():
    async with core() as (api, d):
        runs: list[int] = []

        @command("cap")
        def cap(n: int) -> None:
            runs.append(n)

        api.register_command(cap)
        kb = client(api).keyboard
        kb.transient(KeyBind("a", cmd("cap", n=1)), label="caps")
        [info] = kb.describe().transients
        assert info.bindings == (KeyBind("a", cmd("cap", n=1)),)
        [choice] = [c for c in kb.describe().choices if c.chord == chord("a")]
        assert choice.bound is not None and choice.bound.args == (("n", 1),)
        await d.press("a")
        [rec] = [r for r in logged(api, CommandInvoked) if r.event.command == "cap"]
        assert runs == [1] and rec.event.binding is not None and rec.event.binding.args == (("n", 1),)
