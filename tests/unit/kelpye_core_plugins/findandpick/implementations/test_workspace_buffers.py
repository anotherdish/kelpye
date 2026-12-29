"""The workspace-buffers picker: which Buffers it lists, what its rows say, and
where picking one goes, driven through a Client."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.terminal import Launch, LiveTerminal, TerminalState
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import HARNESS, TERMINAL, BufferType
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import Mouse, MouseKind
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import BuffersPicker, WorkspaceBuffersPicker
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.findandpick.interfaces.commands import (
    findandpick_buffers,
    findandpick_resume,
    findandpick_workspace_buffers,
)
from tests import own_init
from tests.unit.interfaces.harness import Driver, async_test, core, edit
from tests.unit.interfaces.ui.ui_helpers import client as client_of
from tests.unit.interfaces.ui.ui_helpers import until

RUN = findandpick_workspace_buffers
START = Position(0, 0)


def at(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


class World:
    def __init__(self, api: UserApi, driver: Driver, tmp: Path) -> None:
        self.api, self.d, self.tmp = api, driver, tmp
        self.client: ClientContext = client_of(api)

    async def open(self, name: str, text: str = "text\n") -> Buffer:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return await self.api.buffers.open(at(path))

    async def terminal(self, name: str, cwd: Path, code: str = "input()", type: BufferType = TERMINAL) -> LiveTerminal:
        launch = Launch((sys.executable, "-u", "-c", f"print('t-{name}')\n{code}"), at(cwd))
        t = await self.api.terminals.start(launch, name=name, type=type)
        await until(lambda: t.reader is not None and f"t-{name}" in t.reader.text(scrollback=True))
        return t

    async def rows(self, **args: Any) -> dict[str, str]:
        """What it lists unattended, as an agent gets it."""
        rows = await self.api.commands.run(RUN.name, view=self.client.view, unattended=True, **args)
        return {row["label"]: row["detail"] for row in rows}

    @asynccontextmanager
    async def picking(self, command: Any = RUN) -> AsyncIterator[asyncio.Task[Any]]:
        task = asyncio.ensure_future(self.api.commands.run(command, view=self.client.view))
        await until(lambda: task.done() or self.client.prompt.active is not None and not self.client.prompt.active.loading)
        yield task
        if not task.done():
            await self.d.press("C-g")
            await until(task.done)

    def labels(self) -> list[str]:
        active = self.client.prompt.active
        assert active is not None
        return [c.label for c in active.candidates]

    def preview(self) -> View:
        return next(f for f in self.client.layout.floats() if f.buffer.name == "*findandpick preview*")

    def peeked(self) -> Buffer | None:
        peek = self.preview().peeking
        return peek.buffer if peek is not None else None


@asynccontextmanager
async def world(tmp_path: Path, setup: Any = None) -> AsyncIterator[World]:
    for root in ("one", "one/nested", "two"):
        (tmp_path / root / ".git").mkdir(parents=True)

    def init(api: UserApi) -> None:
        own_init.activate(api)
        if setup is not None:
            setup(api)

    async with core(init) as (api, driver):
        assert driver is not None
        yield World(api, driver, tmp_path)


@async_test
async def test_it_lists_the_buffers_of_the_workspace_of_the_buffer_it_is_opened_from(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        a, _, two = await w.open("one/src/a.py"), await w.open("one/nested/n.py"), await w.open("two/t.md")
        await w.open("loose.txt")
        w.api.buffers.create("hidden", listed=False, directory=at(tmp_path / "one"))
        await w.open("one/b.txt")
        edit(a, START, "x")
        w.client.view.show(a)
        current = w.client.workspace
        assert await w.rows() == {"b.txt": "Text  b.txt", "a.py": "Python  [+]  src/a.py"}
        assert list(await w.rows()) == ["b.txt", "a.py"], "the current Buffer comes last"
        w.client.view.show(two)
        assert await w.rows() == {"t.md": "Markdown  t.md"} and w.client.workspace == current
        assert set(await w.rows(cwd=str(tmp_path / "one"))) == {"b.txt", "a.py"}
        assert set(await w.rows(query="python", cwd=str(tmp_path / "one"))) == {"a.py"}


@async_test
async def test_without_a_workspace_it_lists_the_current_ones_or_says_what_to_do(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        a = await w.open("one/a.py")
        w.client.view.show(w.api.buffers.create("loose", directory=at(tmp_path)))
        assert w.client.workspace is None
        with pytest.raises(ValueError, match="workspace-list"):
            await w.rows()
        assert a.workspace_binding is not None
        w.client.set_workspace(a.workspace_binding.workspace)
        assert set(await w.rows()) == {"a.py"}


@async_test
async def test_a_terminal_stays_with_the_workspace_it_was_started_in(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        await w.open("one/a.py")
        two = await w.open("two/t.md")
        moves = f"print('\\x1b]7;file://{tmp_path}/two\\x07'); print('t-moved'); input()"
        t = await w.terminal("shell", tmp_path / "one", moves)
        await until(lambda: t.buffer.directory == at(tmp_path / "two"))
        w.client.view.show(two)
        assert "shell" not in await w.rows()
        w.client.view.show(t.buffer)
        assert set(await w.rows()) == {"shell", "a.py"}, "opened from it too"
        assert two.workspace_binding is not None
        w.api.buffers.set_workspace(t.buffer, two.workspace_binding.workspace)
        assert set(await w.rows()) == {"shell", "t.md"}, "one chosen for the Buffer comes first"


@async_test
async def test_rows_say_what_a_terminal_is_doing(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        w.client.view.show(await w.open("one/a.py"))
        titled = await w.terminal("titled", tmp_path / "one", "print('\\x1b]0;building\\x07'); input()")
        ended = await w.terminal("ended", tmp_path / "one", "raise SystemExit(3)")
        await w.terminal("robot", tmp_path / "one", type=HARNESS)
        await until(lambda: ended.state is TerminalState.ENDED and titled.title == "building")
        rows = await w.rows()
        assert (rows["titled"], rows["ended"], rows["robot"]) == (
            "Terminal  building", "Terminal  exited 3", "Agent  running")
        assert set(await w.rows(query="agent")) == {"robot"}


@async_test
async def test_picking_goes_to_a_terminal_on_screen_and_shows_a_file_here(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        a, b = await w.open("one/a.py"), await w.open("one/b.py")
        t = await w.terminal("shell", tmp_path / "one")
        here = w.client.view
        here.show(a)
        there = w.client.layout.open(t.buffer, beside=here, focus=False)
        for wanted, view, shown in (("shell", there, t.buffer), ("b.py", here, b)):
            w.client.layout.focus(here)
            async with w.picking() as task:
                await w.d.type(wanted)
                await until(lambda: w.labels() == [wanted])  # noqa: B023 - awaited in the loop
                await w.d.press("RET")
                await until(task.done)
                task.result()
            assert w.client.layout.active is view and view.buffer is shown
        assert here.buffer is b


@async_test
async def test_a_split_of_a_terminal_on_screen_opens_another_view(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        w.client.view.show(await w.open("one/a.py"))
        t = await w.terminal("shell", tmp_path / "one")
        w.client.layout.open(t.buffer, beside=w.client.view, focus=False)
        async with w.picking() as task:
            await w.d.type("shell")
            await until(lambda: w.labels() == ["shell"])
            await w.d.press("C-v")
            await until(task.done)
        assert sum(v.buffer is t.buffer for v in w.client.layout.views()) == 2


@pytest.mark.parametrize("picker", [findandpick_buffers, RUN], ids=["buffers", "workspace-buffers"])
def test_previewing_only_looks(tmp_path: Path, picker: Any) -> None:
    @async_test
    async def go() -> None:
        async with world(tmp_path) as w:
            t = await w.terminal("shell", tmp_path / "one")
            ended = await w.terminal("ended", tmp_path / "one", "raise SystemExit(1)")
            await until(lambda: ended.state is TerminalState.ENDED)
            b, a = await w.open("one/b.py", "live = 1\n"), await w.open("one/a.py")
            w.client.view.show(a)
            order, sizes = list(w.api.buffers.all()), (t.size, ended.size)
            async with w.picking(picker):
                for buffer, sees in ((t.buffer, "t-shell"), (ended.buffer, "t-ended"), (b, "live = 1")):
                    prompt = w.client.prompt.active
                    assert prompt is not None
                    i = w.labels().index(buffer.name)
                    assert prompt.selected is not None
                    w.client.prompt.move(i - prompt.selected)
                    await until(lambda: w.peeked() is buffer)  # noqa: B023 - awaited in the loop
                    await until(lambda: any(sees in x for x in w.d.lines(w.preview().id)))  # noqa: B023
                edit(b, START, "still ")
                await until(lambda: any("still live" in x for x in w.d.lines(w.preview().id)))
            assert list(w.api.buffers.all()) == order and (t.size, ended.size) == sizes
            assert ended.snapshot is None and str(ended.buffer.text) == "", "no copy mode"

    go()


@async_test
async def test_the_wheel_and_the_preview_keys_scroll_what_is_previewed(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        long = await w.open("one/long.py", "\n".join(f"n{i}" for i in range(200)))
        w.client.view.show(long)

        def top() -> str:
            return w.d.lines(w.preview().id)[0].strip()

        async with w.picking():
            await until(lambda: w.peeked() is long and top() == "n0")
            frame = w.d.view_frame(w.preview().id)
            assert frame is not None
            await w.d.send(Mouse(MouseKind.WHEEL_DOWN, frame.area.top, frame.area.left))
            await until(lambda: top() == "n3")
            await w.d.press("C-d")
            await until(lambda: top() not in ("n0", "n3"))
        assert w.client.view.top_line == 0


@async_test
async def test_killing_the_buffer_it_was_opened_from_keeps_the_workspace_and_resume_goes_back(tmp_path: Path) -> None:
    async with world(tmp_path) as w:
        two = await w.open("two/t.md")
        await w.open("one/b.py")
        a = await w.open("one/a.py")
        w.client.view.show(two)
        w.client.view.show(a)
        async with w.picking():
            await w.d.type("a.py")
            await until(lambda: w.labels() == ["a.py"])
            await w.d.press("M-d")
            await until(lambda: w.api.buffers.get(a.id) is None and w.client.prompt.active is not None)
            await w.d.press("DEL DEL DEL DEL")
            await until(lambda: w.labels() == ["b.py"])
        w.client.view.show(two)
        async with w.picking(findandpick_resume):
            assert w.labels() == ["b.py"]


@async_test
async def test_its_keys_are_configured_apart_from_the_buffers_picker(tmp_path: Path) -> None:
    def setup(api: UserApi) -> None:
        api.configure(WorkspaceBuffersPicker, keys={NORMAL: {"x x": "kill"}})
        api.in_scope(NORMAL).keymap.bind(KeyBind("Z B", RUN))

    async with world(tmp_path, setup) as w:
        w.client.view.show(await w.open("one/a.py"))
        await w.d.press("Z B")
        await until(lambda: w.client.prompt.active is not None and w.labels() == ["a.py"])
        await w.d.press("C-g")
        get = w.api.settings.get
        ours, theirs = (w.api.settings.find(f"{c.name}.keys") for c in (WorkspaceBuffersPicker, BuffersPicker))
        assert ours is not None and theirs is not None and get(ours) == {NORMAL: {"x x": "kill"}} != get(theirs)
