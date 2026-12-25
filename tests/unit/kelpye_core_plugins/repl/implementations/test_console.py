"""The Console beyond the plugins/repl.py contract tests: how the input
region is kept editable and the transcript isn't, rebuilding a closed
Console, and Console runs an Agent Session asks for."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye_core_plugins.repl.interfaces import PYTHON_CONSOLE
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.runtime.python import EvaluationStarted
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.client import Mouse, MouseKind
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins import AgentPlugin, ReplPlugin
from kelpye_core_plugins.editing.interfaces.commands import pointer_scroll
from kelpye_core_plugins.repl.interfaces.commands import repl, repl_console_submit
from tests import own_init
from tests.unit.interfaces.harness import (
    agent,
    allow_agents,
    async_test,
    core,
    editing,
    isolate_state,
    logged,
    register,
    screen,
)
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def setup(api: UserApi) -> None:
    editing(api)
    allow_agents(api, repl, repl_console_submit)

    def t_backspace(ctx: CommandContext) -> None:
        head = ctx.view.selections.main.head
        t = ctx.view.buffer.text
        if head != Position(0, 0):
            ctx.view.buffer.apply([TextEdit(Range(t.position_at(t.offset_of(head) - 1), head), "")])

    t_backspace = register(api, t_backspace, "t-backspace")
    api.keymap.bind(KeyBind("C-h", t_backspace))
    api.enable(ReplPlugin)
    own_init.bind(api, *own_init.CONSOLES, *own_init.REPL)


async def opened(api: PluginApi) -> View:
    await api.commands.run(repl)
    return client(api).view


def text(v: View) -> str:
    return str(v.buffer.text)


@async_test
async def test_backspace_edits_the_input_but_not_past_its_start() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        v = await opened(api)
        await d.type("12")
        await d.press("RET")
        await until(lambda: "Out[1]: 12" in text(v))
        drawn = text(v)
        await d.type("ab")
        await d.press("C-h")
        assert text(v) == drawn + "a"
        await d.press("C-h")
        await d.press("C-h")  # at the input's start: would delete the transcript's last newline
        assert text(v) == drawn
        assert v.buffer.read_only


@async_test
async def test_the_input_is_drawn_after_a_prompt_numbered_for_the_next_evaluation() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        v = await opened(api)
        await d.type("7")
        await until(lambda: "In [1]: 7" in screen(d))
        await d.press("RET")
        await until(lambda: "Out[1]: " in text(v))
        await d.type("if 1:")
        await d.press("RET")  # incomplete: a newline and an indent
        await d.type("2")
        await until(lambda: "In [2]: if 1:" in screen(d) and "   ...:     2" in screen(d))
        assert "In [" not in text(v).split("\n\n")[-1]  # drawn, not in the Buffer


@async_test
async def test_a_closed_console_is_drawn_again_when_reopened() -> None:
    async with core(setup) as (api, _):
        v = await opened(api)
        await api.python.evaluate("'t-kept'")
        await until(lambda: "Out[1]: 't-kept'" in text(v))
        api.buffers.close(v.buffer)
        v = await opened(api)
        assert "Out[1]: 't-kept'" in text(v)


@async_test
async def test_an_agent_can_open_the_console_but_not_submit_as_it() -> None:
    def with_agent_tools(api: UserApi) -> None:
        setup(api)
        api.enable(AgentPlugin)

    async with core(with_agent_tools) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        opened_ = await channel.call("agent-command-run", {"command": repl.name})
        assert "\"outcome\":\"completed\"" in str(opened_.content[0])
        layout = client(api).layout
        [v] = [v for v in layout.views() if v.buffer.name == PYTHON_CONSOLE]
        got_key = api.keys.resolve(parse_keys("RET"), v)  # bound though an agent opened it
        assert isinstance(got_key, Bound) and got_key.command == repl_console_submit.name
        layout.focus(v)
        await d.type("1")
        got = await channel.call("agent-command-run", {"command": repl_console_submit.name, "view": v.id})
        assert '"outcome":"failed"' in str(got.content[0])
        assert logged(api, EvaluationStarted) == []
        assert text(v).endswith("1")


@async_test
async def test_scrolling_under_the_pointer_keeps_typing_the_cursor_and_the_draft() -> None:
    def init(api: UserApi) -> None:
        setup(api)
        api.in_scope(LIVE_INPUT).keymap.bind(KeyBind("<wheel-up>", pointer_scroll.with_args(rows=-5)))

    async with core(init) as (api, d):
        v = await opened(api)
        await api.python.evaluate("for i in range(200): print(i)", console=True)
        await until(lambda: "199" in str(v.buffer.text))
        await d.type("draft")
        await until(lambda: d.view_frame(v.id) is not None and v.top_line > 5)
        vf, top, head = d.view_frame(v.id), v.top_line, v.selections.main.head
        assert vf is not None
        await d.send(Mouse(MouseKind.WHEEL_UP, vf.area.top, vf.area.left))
        await until(lambda: v.top_line == top - 5)
        assert LIVE_INPUT in v.types and v.selections.main.head == head
        await d.type("!")
        assert str(v.buffer.text).endswith("draft!")
        assert v.visible_rows()[-1].end >= v.selections.main.head  # typing shows the input again
