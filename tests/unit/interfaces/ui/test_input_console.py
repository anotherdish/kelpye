"""``ui/console.py``: a read-only transcript its owner draws, above an
input region the user edits through ordinary Commands."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import pytest

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import ReadOnlyError
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.console import Caret, Console, InputConsole
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT, ViewType
from tests.unit.interfaces.harness import async_test, core, editing, register
from tests.unit.interfaces.runtime.test_plugin import plugin
from tests.unit.interfaces.ui.ui_helpers import client, until


class Holder(dict[str, Any]):
    """The InputConsole under test and its owner, a Plugin (the commands typing into it run as the user Plugin, not its owner)."""

    @property
    def t(self) -> InputConsole:
        return self["t"]

    def acting(self) -> AbstractContextManager[None]:
        return self["owner"].as_owner()


def show(api: PluginApi, t: InputConsole) -> View:
    """The active View, typing in ``t``."""
    v = client(api).view
    v.show(t.buffer)
    v.enter(LIVE_INPUT)
    t.before_type(v, Caret.END)  # LIVE_INPUT's own events come later
    return v


def setup(holder: Holder) -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        editing(api)

        def t_backspace(ctx: CommandContext) -> None:
            head = ctx.view.selections.main.head
            t = ctx.view.buffer.text
            if head != Position(0, 0):
                ctx.view.buffer.apply([TextEdit(Range(t.position_at(t.offset_of(head) - 1), head), "")])

        t_backspace = register(api, t_backspace, "t-backspace")
        api.keymap.bind(KeyBind("C-h", t_backspace))

        def activate(owner: PluginApi) -> None:
            holder["owner"] = owner
            holder["t"] = InputConsole(owner, owner.buffers.create("*t-console*", text="one\n", read_only=True))

        api.enable(plugin("t-owner", activate))

    return init


@async_test
async def test_typing_edits_only_the_input_and_the_buffer_stays_read_only() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        assert d is not None
        t = holder.t
        v = show(api, t)
        v.select(SelectionSet.cursor(t.input_start()))
        await d.type("ab")
        assert t.input_text() == "ab" and str(t.buffer.text) == "one\nab"
        await d.press("C-h C-h C-h")  # the third would delete the transcript's newline
        assert str(t.buffer.text) == "one\n"
        assert t.buffer.read_only


@async_test
async def test_owner_appends_keep_the_input_and_cursors_in_it() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        assert d is not None
        t = holder.t
        v = show(api, t)
        with holder.acting():
            t.set_input("draft", cursor=2)
            t.append("two\n")
            t.replace(0, 4, "ONE\n")
        assert str(t.buffer.text) == "ONE\ntwo\ndraft"
        assert t.text == "ONE\ntwo\n" and t.input_text() == "draft"
        assert t.buffer.text.offset_of(v.selections.main.head) == t.length + 2
        assert not t.buffer.undo()  # owner edits aren't undo steps


@async_test
async def test_insert_goes_to_the_end_when_the_cursor_is_in_the_transcript() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        t = holder.t
        v = show(api, t)
        with holder.acting():
            t.set_input("ab", v, 1)
            t.insert(v, "X")
            assert t.input_text() == "aXb" and t.cursor(v) == 2
            v.select(SelectionSet.cursor(Position(0, 0)))
            assert not t.in_input(v)
            t.insert(v, "!")
        assert t.input_text() == "aXb!"


@async_test
async def test_owner_changes_move_where_editing_starts() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, _):
        t = holder.t
        show(api, t)
        b = t.buffer
        assert b.editable_at(Position(1, 0)) and not b.editable_at(Position(0, 3))
        with holder.acting():
            t.append("two\n")
        assert b.editable_at(Position(2, 0)) and not b.editable_at(Position(1, 0))


@async_test
async def test_a_batch_reaching_into_the_transcript_changes_nothing() -> None:
    holder = Holder()
    async with core(setup(holder)):
        t = holder.t
        end = t.input_start()
        with pytest.raises(ReadOnlyError):
            t.buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "x"), TextEdit(Range(end, end), "y")])
        assert str(t.buffer.text) == "one\n"


@async_test
async def test_the_transcript_is_locked_while_a_command_waits() -> None:
    """A Command awaiting something in a transcript's View unlocks nothing."""
    holder = Holder()
    waiting, go = asyncio.Event(), asyncio.Event()

    def init(api: UserApi) -> None:
        setup(holder)(api)

        async def t_wait(ctx: CommandContext) -> None:
            waiting.set()
            await go.wait()

        register(api, t_wait, "t-wait")

    async with core(init) as (api, _):
        t = holder.t
        v = show(api, t)
        v.select(SelectionSet.cursor(t.input_start()))
        run = asyncio.ensure_future(api.commands.run("t-wait", view=v))
        await waiting.wait()
        with pytest.raises(ReadOnlyError):
            t.buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 1)), "")])
        go.set()
        await run


@async_test
async def test_undo_reaches_only_the_input() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, _):
        t = holder.t
        show(api, t)
        end = t.input_start()
        t.buffer.apply([TextEdit(Range(end, end), "ab")])
        assert t.buffer.undo() and t.input_text() == "" and str(t.buffer.text) == "one\n"
        assert t.buffer.redo() and t.input_text() == "ab"


@pytest.mark.security
@async_test
async def test_only_the_owner_says_where_editing_starts() -> None:
    holder = Holder()
    async with core(setup(holder)):
        with pytest.raises(ReadOnlyError):
            holder.t.buffer.set_editable_from(0)
        assert not holder.t.buffer.editable_at(Position(0, 0))


@async_test
async def test_a_view_scrolled_away_from_its_cursor_stays_there() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, _):
        t = holder.t
        v = show(api, t)
        v.select(SelectionSet.cursor(t.input_start()))
        with holder.acting():
            t.append("line\n" * 200)
            assert v.top_line > 100  # following the input
            v.scroll_to(0)
            t.append("more\n")
        assert v.top_line == 0 and v.selections.main.head == t.input_start()


BROWSING = ViewType("t-browsing", parent=INPUT)


def typing(holder: Holder) -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        setup(holder)(api)
        api.register_view_type(BROWSING)

    return init


@async_test
async def test_another_owner_can_browse_and_type_through_the_service() -> None:
    """Its methods lock a Buffer their caller doesn't own."""
    holder = Holder()
    async with core(typing(holder)) as (api, _):
        t = holder.t
        v = show(api, t)
        end = t.input_start()
        console = api.service(Console, at=v)
        console.before_browse(v)
        v.enter(BROWSING)
        assert not t.buffer.editable_at(end)
        console.before_type(v, Caret.END)
        v.enter(LIVE_INPUT)
        assert t.buffer.editable_at(end)


@async_test
async def test_the_input_is_locked_only_while_you_type_in_no_view() -> None:
    holder = Holder()
    async with core(typing(holder)) as (api, _):
        t = holder.t
        layout = client(api).layout
        a = client(api).view
        a.show(t.buffer)
        a.enter(LIVE_INPUT)
        b = layout.open(t.buffer, beside=a)
        b.enter(LIVE_INPUT)
        end = t.input_start()
        for v, editable in ((a, True), (b, False)):
            api.service(Console, at=v).before_browse(v)
            v.enter(BROWSING)
            assert t.buffer.editable_at(end) is editable
        layout.close(a)
        b.enter(LIVE_INPUT)
        await until(lambda: t.buffer.editable_at(end))


@async_test
async def test_the_input_locks_when_the_view_you_type_in_shows_another_buffer() -> None:
    holder = Holder()
    async with core(typing(holder)) as (api, _):
        t = holder.t
        a = show(api, t)
        b = client(api).layout.open(t.buffer, beside=a)
        b.enter(BROWSING)
        end = t.input_start()
        await asyncio.sleep(0.05)  # b's own Events, which would lock it too
        assert t.buffer.editable_at(end)
        a.show(api.buffers.create("t-other"))
        await until(lambda: not t.buffer.editable_at(end))


@pytest.mark.parametrize(("at", "col"), [(Caret.HERE, 1), (Caret.AFTER, 2), (Caret.END, 3)])
@async_test
async def test_typing_resumes_at_the_caret(at: Caret, col: int) -> None:
    holder = Holder()
    async with core(typing(holder)) as (api, _):
        t = holder.t
        v = client(api).view
        v.show(t.buffer)
        with holder.acting():
            t.set_input("abc", v, 1)
        t.before_type(v, at)
        assert v.selections.main.head == Position(1, col)
        v.select(SelectionSet.cursor(Position(0, 0)))
        t.before_type(v, at)
        assert v.selections.main.head == Position(1, 3)  # from the transcript: the input's end


@async_test
async def test_a_cursor_leaving_the_input_while_typing_comes_back() -> None:
    holder = Holder()
    async with core(typing(holder)) as (api, _):
        t = holder.t
        v = show(api, t)
        v.select(SelectionSet.cursor(Position(0, 1)))
        await until(lambda: v.selections.main.head == t.input_start())
        v.enter(BROWSING)
        v.select(SelectionSet.cursor(Position(0, 1)))
        await asyncio.sleep(0.05)
        assert v.selections.main.head == Position(0, 1)
