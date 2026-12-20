"""``ui/transcript.py``: a read-only transcript its owner draws, above an
input region the user edits through ordinary Commands."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.transcript import Transcript
from tests.unit.interfaces.harness import async_test, core, editing, register
from tests.unit.interfaces.ui.ui_helpers import client


class Holder(dict[str, Any]):
    """The Transcript under test and its owner, a child of the user Plugin
    (the commands typing into it run as the user Plugin, not its owner)."""

    @property
    def t(self) -> Transcript:
        return self["t"]

    def acting(self) -> AbstractContextManager[None]:
        return self["owner"].acting()


def setup(holder: Holder) -> Callable[[UserApi], None]:
    def init(api: UserApi) -> None:
        editing(api)

        def t_backspace(ctx: CommandContext) -> None:
            head = ctx.view.selections.main.head
            t = ctx.view.buffer.text
            if head != Position(0, 0):
                ctx.view.buffer.apply([TextEdit(Range(t.position_at(t.offset_of(head) - 1), head), "")])

        register(api, t_backspace, "t-backspace")
        api.keymap.bind(KeyBind("C-h", "t-backspace"))
        owner = holder["owner"] = api.child("t-owner")
        with owner.acting():
            b = api.buffers.create("*t-transcript*", text="one\n", read_only=True)
        t = holder["t"] = Transcript(api, b)
        api.add_middleware(Transcript.middleware(lambda buffer: t if buffer.id == t.buffer.id else None))

    return init


@async_test
async def test_typing_edits_only_the_input_and_the_buffer_stays_read_only() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        assert d is not None
        t = holder.t
        v = client(api).view
        v.show(t.buffer)
        v.select(SelectionSet.cursor(t.input_start()))
        await d.type("ab")
        assert t.input_text() == "ab" and str(t.buffer.text) == "one\nab"
        await d.press("C-h C-h C-h")  # the third would delete the transcript's newline
        assert str(t.buffer.text) == "one\n"
        assert t.buffer.read_only


@async_test
async def test_a_view_in_the_transcript_cant_edit() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        assert d is not None
        t = holder.t
        v = client(api).view
        v.show(t.buffer)
        v.select(SelectionSet.cursor(Position(0, 1)))
        await d.type("x")
        assert str(t.buffer.text) == "one\n"


@async_test
async def test_owner_appends_keep_the_input_and_cursors_in_it() -> None:
    holder = Holder()
    async with core(setup(holder)) as (api, d):
        assert d is not None
        t = holder.t
        v = client(api).view
        v.show(t.buffer)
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
        v = client(api).view
        v.show(t.buffer)
        with holder.acting():
            t.set_input("ab", v, 1)
            t.insert(v, "X")
            assert t.input_text() == "aXb" and t.cursor(v) == 2
            v.select(SelectionSet.cursor(Position(0, 0)))
            assert not t.in_input(v)
            t.insert(v, "!")
        assert t.input_text() == "aXb!"
