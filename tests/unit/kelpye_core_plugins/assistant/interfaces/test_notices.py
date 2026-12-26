"""When the user is told about an agent: it needs them and they are elsewhere,
or it finished out of their sight."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.interfaces.commands import config_reload
from kelpye.interfaces.runtime.agent_sessions import HarnessState
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.terminal import LiveTerminal
from kelpye.interfaces.ui.client import WindowFocus
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins.assistant.implementations import notices
from kelpye_core_plugins.assistant.interfaces import NOTIFY
from tests.unit.interfaces.harness import HELLO, Driver, async_test
from tests.unit.interfaces.runtime.harness_helpers import Mod
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env


class Agent:
    """A linked harness that says what it does; each call replaces the last."""

    def __init__(self, e: Env, mod: Mod, terminal: LiveTerminal) -> None:
        self.e, self.mod, self.terminal = e, mod, terminal
        self.calls: list[asyncio.Task[object]] = []

    async def says(self, state: str) -> None:
        self.calls.append(asyncio.create_task(self.mod.sync(state)))
        await asyncio.sleep(0.08)  # past SETTLE_SECONDS

    def live(self) -> list[str]:
        return [n.text.split(" ", 1)[1] for n in self.e.api.notifications.history(live=True)
                if n.key is not None and n.key.startswith("harness s")]

    def ever(self) -> int:
        return len([n for n in self.e.api.notifications.history() if n.key is not None and n.key.startswith("harness s")])


@asynccontextmanager
async def agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                then: Callable[[UserApi], None] | None = None) -> AsyncIterator[Agent]:
    monkeypatch.setattr(notices, "SETTLE_SECONDS", 0.02)
    async with env(monkeypatch, tmp_path, linked=True, then=then) as e:
        _, t = await e.new()
        a = Agent(e, await Mod.of(e.api, e.starts()[0]), t)
        yield a
        for c in a.calls:
            c.cancel()


@async_test
async def test_needing_the_user_is_told_until_they_go_there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        layout = client(a.e.api).layout
        own = layout.active
        await a.says("needs-you")
        assert a.live() == []  # they are in it
        await a.says("working")
        layout.focus(a.e.code)
        await a.says("needs-you")
        assert a.live() == ["needs you"]
        layout.focus(own)
        await until(lambda: a.live() == [])


@async_test
async def test_it_goes_once_the_agent_no_longer_needs_them(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        client(a.e.api).layout.focus(a.e.code)
        await a.says("needs-you")
        assert a.live() == ["needs you"]
        await a.says("working")
        assert a.live() == [] and a.ever() == 1


@async_test
async def test_finishing_is_told_only_out_of_sight(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        layout = client(a.e.api).layout
        layout.focus(a.e.code)
        await a.says("working")
        await a.says("idle")
        assert a.ever() == 0  # in the dock beside the code
        layout.set_dock_shown(Region.RIGHT, False)
        await a.says("working")
        await a.says("idle")
        assert a.live() == ["finished"]


@async_test
async def test_another_window_in_front_counts_as_away(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        await a.e.d.session.send(WindowFocus(False))
        await a.says("needs-you")
        assert a.live() == ["needs you"]
        await a.e.d.session.send(WindowFocus(True))
        await until(lambda: a.live() == [])


@async_test
async def test_starting_and_passing_states_and_the_setting_off_are_silent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        client(a.e.api).layout.focus(a.e.code)
        client(a.e.api).layout.set_dock_shown(Region.RIGHT, False)
        await a.says("idle")  # its first word
        a.calls.append(asyncio.create_task(a.mod.sync("needs-you")))
        await asyncio.sleep(0.005)
        await a.says("working")
        assert a.ever() == 0
        a.e.api.values.set(NOTIFY, False)
        await a.says("needs-you")
        assert a.ever() == 0


@async_test
async def test_a_state_that_flaps_is_told_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        client(a.e.api).layout.focus(a.e.code)
        for _ in range(10):
            for state in ("needs-you", "working"):
                a.calls.append(asyncio.create_task(a.mod.sync(state)))
                await asyncio.sleep(0)
        await a.says("needs-you")
        assert a.live() == ["needs you"] and a.ever() == 1


@async_test
async def test_a_client_left_on_the_agent_doesnt_hide_it_from_the_one_in_use(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with agent(monkeypatch, tmp_path) as a:
        api = a.e.api
        first = client(api)
        assert first.layout.active.buffer is a.terminal.buffer
        other = Driver(await a.e.api.core.attach(HELLO))
        try:
            await other.press("<left>")
            assert client(api).client_id != first.client_id
            client(api).layout.active.show(a.e.code.buffer)
            await a.e.d.session.send(WindowFocus(False))  # the window they left says so last
            await a.says("needs-you")
            assert a.live() == ["needs you"]
        finally:
            await other.close()


@pytest.mark.usefixtures("reloads_plugins")
@pytest.mark.parametrize(("before", "during", "after"), [
    ("needs-you", HarnessState.WORKING, []), ("working", HarnessState.NEEDS_YOU, ["needs you"]),
    ("needs-you", HarnessState.NEEDS_YOU, ["needs you"])])
@async_test
async def test_what_a_reload_misses_is_made_good(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, before: str, during: HarnessState, after: list[str]) -> None:
    def while_unloaded(api: UserApi) -> None:
        for s in api.core.agents.sessions:
            assert s.link is not None
            s.link._become(during)

    async with agent(monkeypatch, tmp_path, then=while_unloaded) as a:
        client(a.e.api).layout.focus(a.e.code)
        await a.says(before)
        told = a.ever()
        await a.e.run(config_reload.name)
        await until(lambda: a.live() == after)  # one missed is told after the new load's own SETTLE_SECONDS
        assert a.ever() == told + (before == "working")
