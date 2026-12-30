"""Session limits (ui/client.py ``Session``, ``MAX_PENDING_INPUTS``,
``MAX_PENDING_OUTPUTS``): C-g still cancels a busy command however many
inputs are waiting, and a Client that falls too far behind is detached.
Both hold in process and over the wire (``KELPYE_WIRE=socket``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.implementations.core.frame import FrameBuilder
from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import AppearanceChanged, CommandFailed, CommandInvoked, KeyInput
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.ui.client import (
    MAX_PENDING_INPUTS,
    MAX_PENDING_OUTPUTS,
    Exit,
    Frame,
    Mouse,
    MouseKind,
    Resize,
    Size,
    TextInput,
    WindowFocus,
)
from kelpye.interfaces.ui.keymap import Key, KeyBind, KeyChord, Mod
from kelpye.interfaces.ui.notification import Level, Notified
from kelpye.interfaces.ui.view import Direction
from tests.unit.interfaces.harness import HELLO, Driver, async_test, clients_core, core, edit, editing, file, logged, register, view
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

C_G = Key(KeyChord("g", Mod.CTRL))


def busy_command(events: list[str]) -> Callable[[UserApi], None]:
    """A setup binding ``b`` to a command that waits until cancelled."""

    def setup(api: UserApi) -> None:
        editing(api)
        t_busy = register(api, wait_forever, "t-busy")
        api.keymap.bind(KeyBind("b", t_busy))

    async def wait_forever() -> None:
        events.append("started")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            events.append("cancelled")
            raise

    return setup


@async_test
async def test_c_g_cancels_a_busy_command() -> None:
    events: list[str] = []
    async with core(busy_command(events)) as (_, d):
        assert d is not None
        await d.session.send(Key(KeyChord("b"), "b"))
        while "started" not in events:
            await asyncio.sleep(0.01)
        await d.send(C_G)
        assert "cancelled" in events


@async_test
async def test_c_g_cancels_a_busy_command_with_every_input_slot_full() -> None:
    events: list[str] = []
    async with core(busy_command(events)) as (_, d):
        assert d is not None
        await d.session.send(Key(KeyChord("b"), "b"))
        while "started" not in events:
            await asyncio.sleep(0.01)
        for _ in range(MAX_PENDING_INPUTS):
            await d.session.send(WindowFocus(True))
        await d.send(C_G)  # handled, so everything before it was too
        assert "cancelled" in events


@async_test
async def test_a_client_too_far_behind_gets_exit_and_is_detached() -> None:
    async with core() as (api, d):
        assert d is not None
        await d.send(WindowFocus(True))
        c = client(api)
        for _ in range(MAX_PENDING_OUTPUTS + 1):  # all at once: nothing is written in between
            c.set_clipboard("x")
        async with d._changed:
            await d._changed.wait_for(lambda: any(isinstance(o, Exit) for o in d.outputs))
        assert [o for o in d.outputs if isinstance(o, Exit)] == [Exit("the Client fell too far behind", error=True)]
        while api.active_client() is not None:
            await asyncio.sleep(0.01)


@async_test
async def test_send_waits_while_every_input_slot_is_full() -> None:
    # An in-process Session, where ``send`` is the queue itself; over the
    # wire, a Client that far ahead is detached (test_server.py).
    events: list[str] = []
    async with core(busy_command(events), attach=False) as (api, _):
        d = Driver(await api.core.attach(HELLO))
        await d.session.send(Key(KeyChord("b"), "b"))
        while "started" not in events:
            await asyncio.sleep(0.01)
        for _ in range(MAX_PENDING_INPUTS):
            await d.session.send(WindowFocus(True))
        blocked = asyncio.create_task(d.session.send(WindowFocus(True)))
        await asyncio.sleep(0.05)
        assert not blocked.done()
        quit = asyncio.create_task(d.session.send(C_G))  # cancels first, then waits its turn
        seqs = await asyncio.gather(blocked, quit)
        assert sorted(seqs) == [MAX_PENDING_INPUTS + 2, MAX_PENDING_INPUTS + 3]
        await d.settle(max(seqs))
        assert "cancelled" in events
        await d.close()


@async_test
async def test_c_g_gets_through_behind_more_inputs_than_the_session_holds() -> None:
    # Over the wire the extra inputs sit ahead of the C-g in the byte stream;
    # the C-g must still cancel the busy command as soon as it is sent.
    events: list[str] = []
    async with core(busy_command(events)) as (_, d):
        assert d is not None
        await d.session.send(Key(KeyChord("b"), "b"))
        while "started" not in events:
            await asyncio.sleep(0.01)
        n = MAX_PENDING_INPUTS + 100
        sends = [asyncio.create_task(d.session.send(WindowFocus(True))) for _ in range(n)]
        quit = asyncio.create_task(d.session.send(C_G))
        async with asyncio.timeout(2):
            while "cancelled" not in events:
                await asyncio.sleep(0.01)
        seqs = await asyncio.gather(*sends, quit)
        assert sorted(seqs) == list(range(2, n + 3))
        await d.settle(max(seqs))


@async_test
async def test_a_click_maps_cells_to_positions_through_wide_characters_and_tabs() -> None:
    clicks: list[object] = []

    def setup(api: UserApi) -> None:
        editing(api)

        def t_click(ctx: CommandContext) -> None:
            assert ctx.mouse is not None
            clicks.append(ctx.mouse.pos)

        t_click = register(api, t_click, "t-click")
        api.keymap.bind(KeyBind("<mouse-1>", t_click))

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        v.show(api.buffers.create("t", text="中文\tx\néy"))
        await d.send(WindowFocus(True))
        vf = d.view_frame(v.id)
        assert vf is not None
        top, left = vf.area.top, vf.area.left + vf.gutter_width
        # 中 is cells 0-1, 文 2-3, the tab 4-7, x 8; é is cell 0 and y cell 1
        for row, col, want in [(0, 1, P(0, 0)), (0, 3, P(0, 1)), (0, 6, P(0, 2)), (0, 8, P(0, 3)),
                               (0, 20, P(0, 4)), (1, 1, P(1, 2))]:
            await d.send(Mouse(MouseKind.PRESS, top + row, left + col, button=1))
            assert clicks[-1] == want, (row, col)


@async_test
async def test_clicking_into_another_view_keeps_the_prompt_and_clicking_the_echo_area_returns_to_it() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        c = client(api)
        v = view(api)
        other = c.layout.split(v, focus=False)
        await d.send(WindowFocus(True))
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        vf = d.view_frame(other.id)
        assert vf is not None
        await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left + vf.gutter_width, button=1))
        assert c.layout.active is other
        active = c.prompt.active
        assert active is not None and not task.done()
        echo = d.view_frame(active.view.id)
        assert echo is not None
        await d.send(Mouse(MouseKind.PRESS, echo.area.top, echo.area.left, button=1))
        assert c.layout.active is active.view
        await d.type("bo")
        await d.press("RET")
        await until(task.done)
        assert task.result() == "bo"


@async_test
async def test_view_focus_moves_between_the_tree_and_an_active_prompt() -> None:
    async with core(editing) as (api, d):
        c = client(api)
        v = view(api)
        assert c.layout.neighbor(v, Direction.DOWN) is None  # no prompt: the Echo Area isn't focusable
        await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        assert c.prompt.active is not None
        prompt_view = c.prompt.active.view
        c.layout.focus(v)
        assert c.layout.neighbor(v, Direction.DOWN) is prompt_view
        assert c.layout.neighbor(prompt_view, Direction.UP) is v
        assert c.layout.neighbor(prompt_view, Direction.LEFT) is None
        c.prompt.cancel()


@async_test
async def test_a_resize_with_a_new_appearance_updates_dark_and_publishes_once() -> None:
    async with core() as (api, d):
        assert d is not None and HELLO.dark is None
        c = client(api)
        size = (HELLO.width, HELLO.height, HELLO.cell_width, HELLO.cell_height)
        await d.send(Resize(*size, dark=True))
        assert c.dark is True
        await d.send(Resize(*size, dark=True))
        await d.send(Resize(*size, dark=False))
        changes = [r.event.dark for r in logged(api, AppearanceChanged)]
        assert changes == [True, False] and c.dark is False


@async_test
async def test_frames_carry_the_initial_size_setting() -> None:
    async with core(lambda api: api.values.set(cs.INITIAL_SIZE, [120, 40])) as (_, d):
        assert d is not None
        await d.send(WindowFocus(True))
        assert d.frame is not None and d.frame.initial_size == Size(120, 40)


@pytest.mark.parametrize("bad", [(10, 40), (120, 2), (120,), "120x40", (True, 40)])
def test_the_initial_size_setting_refuses_bad_sizes(bad: object) -> None:
    assert cs.INITIAL_SIZE.validate is not None
    with pytest.raises(ValueError):
        cs.INITIAL_SIZE.validate(bad)


@async_test
async def test_files_named_in_hello_open_before_any_input(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "alpha")
    file(tmp_path, "sub/b.txt", "beta")
    (tmp_path / "dir").mkdir()
    hello = dataclasses.replace(HELLO, cwd=str(tmp_path), visit=("a.txt", str(tmp_path / "sub/b.txt"), "new.txt", "dir"))
    async with core(editing, hello=hello) as (api, d):
        assert d is not None
        await until(lambda: d.frame is not None and "dir: " in d.echo())  # the error is shown
        await d.type("x")  # handled after the visits
        names = [b.name for b in api.buffers.all()]
        assert {"a.txt", "b.txt", "new.txt"} <= set(names)
        assert view(api).buffer.name == "a.txt"
        assert view(api).buffer.text.line(0) == "xalpha"
        invoked = [r for r in logged(api, CommandInvoked) if r.event.command == "files-visit"]
        assert len(invoked) == 1 and invoked[0].source == "user"
        new = next(b for b in api.buffers.all() if b.name == "new.txt")
        assert new.text.line(0) == ""


@async_test
async def test_each_input_span_carries_the_inputs_sequence_number() -> None:
    # A Client's own spans join the core's on kelpye.client and kelpye.input.seq.
    async with core() as (api, d):
        assert d is not None
        api.profile.start()
        await d.send(WindowFocus(True))
        await d.send(WindowFocus(False))
        inputs = [dict(r.attrs) for r in api.profile.turns() if r.name == "input"]
        assert sorted(a["kelpye.input.seq"] for a in inputs) == [1, 2]
        assert {a["kelpye.client"] for a in inputs} == {str(d.session.id)}


# --- the task model ---------------------------------------------------------------


@async_test
async def test_a_resumed_command_finishes_before_the_next_input() -> None:
    order: list[str] = []

    def setup(api: UserApi) -> None:
        editing(api)

        async def ask(ctx: CommandContext) -> None:
            await ctx.prompt.read_text("Name: ")
            await asyncio.sleep(0.05)
            order.append("asked")

        t_ask = register(api, ask, "t-ask")
        t_x = register(api, lambda: order.append("x"), "t-x")
        api.keymap.bind(KeyBind("C-c a", t_ask))
        api.keymap.bind(KeyBind("C-c x", t_x))

    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-c a")
        assert client(api).prompt.active is not None
        await d.type("bo")  # typing into the prompt runs other commands meanwhile
        await d.session.send(Key(KeyChord("return")))
        await d.session.send(Key(KeyChord("c", Mod.CTRL)))
        seq = await d.session.send(Key(KeyChord("x"), "x"))
        await d.settle(seq)
        assert order == ["asked", "x"]


@async_test
async def test_c_g_reaches_a_command_parked_behind_later_commands() -> None:
    def setup(api: UserApi) -> None:
        editing(api)

        async def ask(ctx: CommandContext) -> None:
            await ctx.prompt.read_text("Name: ")

        t_ask = register(api, ask, "t-ask")
        api.keymap.bind(KeyBind("C-c a", t_ask))

    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-c a")
        await d.type("abc")
        await d.send(C_G)
        failed = [r.event for r in logged(api, CommandFailed) if r.event.command == "t-ask"]
        assert len(failed) == 1 and failed[0].cancelled
        assert client(api).prompt.active is None


@async_test
async def test_the_queued_c_g_after_the_fast_path_does_nothing_more() -> None:
    events: list[str] = []
    async with core(busy_command(events)) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        await d.session.send(Key(KeyChord("b"), "b"))
        while "started" not in events:
            await asyncio.sleep(0.01)
        await d.send(C_G)
        assert "cancelled" in events
        assert client(api).prompt.active is not None  # the second thing wasn't cancelled
        client(api).prompt.cancel()
        await task


@async_test
async def test_one_code_point_of_text_is_handled_exactly_like_its_key() -> None:
    def setup(api: UserApi) -> None:
        editing(api)
        t_e_acute = register(api, lambda: None, "t-e-acute")
        api.keymap.bind(KeyBind("é", t_e_acute))

    async with core(setup) as (api, d):
        assert d is not None
        await d.send(TextInput("é"))
        await d.send(TextInput("日本"))
        assert [r.event.chord for r in logged(api, KeyInput)] == [KeyChord("é")]
        assert [r.event.command for r in logged(api, CommandInvoked)] == ["t-e-acute", "t-insert"]
        assert view(api).buffer.text.line(0) == "日本"


# --- a Frame that can't be built ------------------------------------------------------------------


class Broken:
    """Makes building any Frame fail while ``on``, counting the attempts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.on = False
        self.failures = 0
        build = FrameBuilder.build

        def failing(builder: FrameBuilder, *args: Any, **kwargs: Any) -> Frame:
            if self.on:
                self.failures += 1
                raise IndexError("t-broken")
            return build(builder, *args, **kwargs)

        monkeypatch.setattr(FrameBuilder, "build", failing)


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> Broken:
    return Broken(monkeypatch)


def test_input_is_handled_while_frames_fail_and_drawing_resumes(broken: Broken) -> None:
    @async_test
    async def go() -> None:
        events: list[str] = []
        async with core(busy_command(events)) as (api, d):
            assert d is not None
            broken.on = True
            await d.session.send(TextInput("x"))
            await until(lambda: view(api).buffer.text.line(0) == "x")
            await d.session.send(Key(KeyChord("b"), "b"))
            await until(lambda: "started" in events)
            await d.session.send(C_G)
            await until(lambda: "cancelled" in events)
            broken.on = False
            await d.send(WindowFocus(True))
            assert d.lines(view(api).id)[0].strip() == "x"

    go()


def test_a_change_without_input_is_drawn_once_frames_build_again(broken: Broken) -> None:
    @async_test
    async def go() -> None:
        async with core(editing) as (api, d):
            assert d is not None
            await d.send(WindowFocus(True))
            broken.on = True
            edit(view(api).buffer, P(0, 0), "a")
            await until(lambda: broken.failures >= 1)
            broken.on = False
            edit(view(api).buffer, P(0, 0), "b")
            await until(lambda: d.lines(view(api).id)[0].strip() == "ba")

    go()


def test_an_outage_is_reported_once_and_not_retried_forever(
        broken: Broken, caplog: pytest.LogCaptureFixture) -> None:
    @async_test
    async def go() -> None:
        async with core(editing) as (api, d):
            assert d is not None
            broken.on = True
            for _ in range(3):
                before = broken.failures
                await d.session.send(TextInput("x"))
                await until(lambda: broken.failures > before)
            await asyncio.sleep(0.2)
            settled = broken.failures
            await asyncio.sleep(0.2)
            assert broken.failures == settled
            assert [n.level for n in api.notifications.history()] == [Level.ERROR]
            errors = [r for r in caplog.records if r.name == "kelpye.session" and r.levelno >= logging.ERROR]
            assert len(errors) == 1

    go()


def test_a_client_that_attaches_while_frames_fail_is_drawn_later(broken: Broken) -> None:
    @async_test
    async def go() -> None:
        async with core(editing) as (api, _):
            broken.on = True
            second = Driver(await clients_core(api).attach(HELLO))
            await until(lambda: broken.failures >= 1)
            broken.on = False
            await second.send(WindowFocus(True))
            assert second.frame is not None
            await second.close()

    go()


def test_an_outage_during_a_secret_prompt_is_announced(broken: Broken) -> None:
    @async_test
    async def go() -> None:
        async with core(editing) as (api, d):
            assert d is not None
            task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
            await d.send(WindowFocus(True))
            broken.on = True
            await d.session.send(TextInput("x"))
            await until(lambda: len(logged(api, Notified)) == 1)
            broken.on = False
            client(api).prompt.cancel()
            await task

    go()
