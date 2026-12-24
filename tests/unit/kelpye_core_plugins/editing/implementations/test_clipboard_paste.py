"""``clipboard-paste``: the Client's clipboard into a Buffer."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins import EditingPlugin, starter
from kelpye_core_plugins.editing.interfaces.commands import clipboard_paste, undo
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until


def setup(api: UserApi) -> None:
    api.enable(EditingPlugin)
    api.keymap.bind(KeyBind("<f5>", clipboard_paste))


def show(api: UserApi, text: str, **kw: Any) -> None:
    view(api).switch(api.buffers.create("t-paste", text=text, **kw))


@async_test
async def test_it_replaces_every_selection_in_one_undo_step() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        show(api, "ab\ncd")
        v = view(api)
        v.select(SelectionSet.of([Selection(P(0, 0), P(0, 1)), Selection(P(1, 2), P(1, 2))], 0))
        d.clipboard = "x\r\ny"  # line breaks arrive as \n
        await d.press("<f5>")
        assert str(v.buffer.text) == "x\nyb\ncdx\ny"
        assert [s.head for s in v.selections.selections] == [P(1, 1), P(3, 1)]
        await api.commands.run(undo, view=v)
        assert str(v.buffer.text) == "ab\ncd"


@async_test
@pytest.mark.parametrize("clipboard", [None, ""])
async def test_an_empty_clipboard_changes_nothing_and_says_so(clipboard: str | None) -> None:
    async with core(setup) as (api, d):
        assert d is not None
        show(api, "ab")
        d.clipboard = clipboard
        with pytest.raises(ValueError, match="clipboard has no text"):
            await api.commands.run(clipboard_paste, view=view(api))
        assert str(view(api).buffer.text) == "ab"


@async_test
async def test_a_read_only_buffer_refuses_it() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        show(api, "ab", read_only=True)
        view(api).buffer.set_read_only(True)
        d.clipboard = "x"
        await d.press("<f5>")
        assert str(view(api).buffer.text) == "ab"


@async_test
async def test_a_view_that_moved_on_meanwhile_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    async with core(setup) as (api, d):
        assert d is not None
        show(api, "ab")
        v = view(api)
        other = api.buffers.create("t-other", text="other")
        asked, answer = asyncio.Event(), asyncio.Event()
        report = d.session.report

        async def late(message: Any) -> None:
            asked.set()
            await answer.wait()
            await report(message)

        monkeypatch.setattr(d.session, "report", late)
        d.clipboard = "x"
        run = asyncio.create_task(api.commands.run(clipboard_paste, view=v))
        await asyncio.wait_for(asked.wait(), 5)
        v.switch(other)
        answer.set()
        with pytest.raises(ValueError, match="no longer shown"):
            await run
        assert str(other.text) == "other"


@async_test
async def test_a_prompt_drops_the_line_end_a_secret_was_copied_with() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "hunter2\n"

        async def ask(ctx: CommandContext) -> str | None:
            return await ctx.prompt.read_text("Password: ", secret=True)

        api.register_command(command("t-ask")(ask))
        task = asyncio.create_task(api.commands.run("t-ask", view=view(api)))
        await until(lambda: client(api).prompt.active is not None)
        active = client(api).prompt.active
        assert active is not None
        await api.commands.run(clipboard_paste, view=active.view)
        client(api).prompt.accept()
        assert await task == "hunter2"


@pytest.mark.security
@async_test
async def test_agents_are_asked_before_they_paste_your_clipboard() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert api.agent_permissions.decide(clipboard_paste.name).policy == "prompt"
