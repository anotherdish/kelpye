"""The Console beyond the plugins/repl.py contract tests: how the input
region is kept editable and the transcript isn't, rebuilding a closed
Console, and Console runs an Agent Session asks for."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye_core_plugins.repl.interfaces import CONSOLE
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.runtime.python import EvaluationStarted
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import AgentPlugin, ReplPlugin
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
    own_init.bind(api, *own_init.REPL)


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
        [v] = [v for v in layout.views() if v.buffer.name == CONSOLE]
        got_key = api.keys.resolve(parse_keys("RET"), v, v.key_state)  # bound though an agent opened it
        assert isinstance(got_key, Bound) and got_key.command == repl_console_submit.name
        layout.focus(v)
        await d.type("1")
        got = await channel.call("agent-command-run", {"command": repl_console_submit.name, "view": v.id})
        assert '"outcome":"failed"' in str(got.content[0])
        assert logged(api, EvaluationStarted) == []
        assert text(v).endswith("1")
