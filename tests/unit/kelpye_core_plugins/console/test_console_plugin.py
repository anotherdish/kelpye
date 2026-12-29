"""The ``console`` Plugin: typing and browsing work the same in the Python
Console and a terminal (an assistant's Thread: ``assistant/interfaces/test_typing.py``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import CONSOLE
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import Mouse, MouseKind
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins import TerminalPlugin, starter
from kelpye_core_plugins.console.interfaces.commands import console_browse, console_paste, console_type
from kelpye_core_plugins.evil.interfaces import NORMAL, VISUAL
from kelpye_core_plugins.repl.interfaces.commands import repl
from kelpye_core_plugins.terminal.interfaces.commands import terminal_new
from tests import own_init
from tests.unit.interfaces.harness import Driver, async_test, core, isolate_state
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def setup(api: UserApi) -> None:
    own_init.activate(api)
    api.enable(TerminalPlugin, shell=("/bin/sh",))
    api.in_scope(CONSOLE & LIVE_INPUT).keymap.bind(KeyBind("<f6>", console_browse))
    api.in_scope(CONSOLE & NORMAL).keymap.bind(KeyBind("<f5>", console_type))


async def python(api: PluginApi, output: str = "above") -> View:
    """The Python Console, with ``output`` in its transcript."""
    await api.commands.run(repl)
    v = client(api).view
    await api.python.evaluate(f"print({output!r})", console=True)
    await until(lambda: f"\n{output}\n" in str(v.buffer.text))
    return v


async def mouse(d: Driver, v: View, kind: MouseKind, at: Position) -> None:
    """``at`` in a line whose text starts at its first cell, right of the gutter."""
    await until(lambda: d.view_frame(v.id) is not None)
    vf = d.view_frame(v.id)
    assert vf is not None
    await d.send(Mouse(kind, vf.text.top + at.line - v.top_line, vf.text.left + vf.gutter_width + at.col, 1))


@async_test
async def test_a_key_bound_once_types_again_in_every_console() -> None:
    async with core(setup) as (api, d):
        for open in (repl, terminal_new):
            await api.commands.run(open)
            v = client(api).view
            await api.commands.run(console_browse, view=v)
            assert NORMAL in v.types
            await d.press("<f5>")
            assert LIVE_INPUT in v.types, open.name


@async_test
async def test_a_browse_key_reaches_a_terminals_program_instead() -> None:
    async with core(setup) as (api, d):
        for open, browses in ((repl, True), (terminal_new, False)):
            await api.commands.run(open)
            v = client(api).view
            await d.press("<f6>")
            assert (NORMAL in v.types) is browses, open.name


@async_test
async def test_browsing_locks_the_draft_at_once() -> None:
    async with core(setup) as (api, d):
        v = await python(api)
        await d.type("draft")
        text = str(v.buffer.text)
        await d.press("<f6> x d d D")
        assert str(v.buffer.text) == text and NORMAL in v.types
        await d.press("<f5>")
        await d.type("!")
        assert str(v.buffer.text) == text + "!"


@async_test
async def test_opening_the_python_console_while_browsing_types_again() -> None:
    async with core(setup) as (api, d):
        v = await python(api)
        await d.press("<f6> g g")
        await api.commands.run(repl)
        await d.type("1")
        assert LIVE_INPUT in v.types and str(v.buffer.text).endswith("\n1")


@async_test
async def test_a_click_in_the_output_browses_there_and_a_drag_selects() -> None:
    async with core(setup) as (api, d):
        v = await python(api)
        line = str(v.buffer.text).split("\n").index("above")
        await mouse(d, v, MouseKind.PRESS, Position(line, 1))
        await until(lambda: NORMAL in v.types)
        assert v.selections.main.head == Position(line, 1)
        await mouse(d, v, MouseKind.DRAG, Position(line, 3))
        await until(lambda: VISUAL in v.types)


@async_test
async def test_a_click_in_the_input_keeps_typing() -> None:
    async with core(setup) as (api, d):
        v = await python(api)
        await d.type("abcdef")
        end = v.selections.main.head
        await mouse(d, v, MouseKind.PRESS, Position(end.line, 9))  # past the drawn prompt
        await until(lambda: v.selections.main.head != end)
        assert LIVE_INPUT in v.types and v.selections.main.head.line == end.line


@async_test
async def test_pasting_the_clipboard_while_browsing_types_again() -> None:
    async with core(setup) as (api, d):
        v = await python(api)
        await d.type("ab")
        await d.press("<f6>")
        d.clipboard = "XY"
        await api.commands.run(console_paste.with_args(clipboard=True), view=v)
        assert LIVE_INPUT in v.types and str(v.buffer.text).endswith("abXY")


@async_test
async def test_console_paste_puts_nothing_in_a_terminal() -> None:
    async with core(setup) as (api, d):
        await api.commands.run(terminal_new)
        v = client(api).view
        await api.commands.run(console_browse, view=v)
        d.clipboard = "XY"
        with pytest.raises(ValueError, match="no input"):
            await api.commands.run(console_paste.with_args(clipboard=True), view=v)
        assert NORMAL in v.types  # your next keys don't go to the shell


@async_test
async def test_an_ended_shell_cant_be_typed_into() -> None:
    async with core(setup) as (api, d):
        await api.commands.run(terminal_new)
        v = client(api).view
        await d.type("kill -KILL $$")
        await d.press("RET")
        await until(lambda: NORMAL in v.types)
        with pytest.raises(ValueError, match="exited"):
            await api.commands.run(console_type, view=v)
        assert NORMAL in v.types


@pytest.mark.security
@async_test
async def test_agents_are_asked_before_typing_or_pasting() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        policy = {c: api.agent_permissions.decide(c.name).policy for c in (console_browse, console_type, console_paste)}
        assert policy == {console_browse: "allow", console_type: "prompt", console_paste: "prompt"}
