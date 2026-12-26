"""Annotations and the live Walkthrough over a ``config-reload``, which imports
the Plugin again: its classes are looked up by name, as those imported here are
the old load's."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.agent import AgentChannel
from kelpye.interfaces.ui.client import Core, start_core
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD, AGENT_LIST, AGENT_WALKTHROUGH, PLUGIN
from kelpye_core_plugins.annotations.interfaces.commands import annotations_clear, annotations_walkthrough_stop
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    HELLO,
    Driver,
    approve,
    asked,
    async_test,
    file,
    isolate_home,
    isolate_state,
    screen,
    workspace,
)
from tests.unit.interfaces.runtime.test_reload import reload, user_api, write
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.implementations.test_tools import error, ok

INIT = """
from kelpye_core_plugins import starter


def activate(api):
    starter.activate(api)
"""


def module(name: str) -> Any:
    return sys.modules[f"kelpye_core_plugins.annotations.{name}"]


def note(exact: str, path: str = "m.py", **kw: Any) -> dict[str, Any]:
    return {"selector": {"kind": "quote", "exact": exact, "path": path}, "body": "why", **kw}


async def attached(c: Core, d: Driver) -> AgentChannel:
    attach = asyncio.create_task(c.attach_agent(AGENT_HELLO))
    await asked(user_api(c), attach)
    if not attach.done():
        await approve(d)
    return await asyncio.wait_for(attach, 5)


def insert(b: Buffer, text: str) -> None:
    b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), text)])


@dataclass
class Env:
    core: Core
    d: Driver
    config: Path
    code: Buffer
    channel: AgentChannel

    @property
    def api(self) -> UserApi:
        return user_api(self.core)

    @property
    def annotations(self) -> Any:
        return self.api.service(module("interfaces.service").Annotations)

    def placed(self) -> dict[str, Any]:
        return {p.annotation.selector.exact: p.resolution for p in self.annotations.placed()}

    def stale(self) -> dict[str, str]:
        return {k: r.reason.value for k, r in self.placed().items() if hasattr(r, "reason")}

    async def add(self, *notes: dict[str, Any]) -> None:
        ok(await self.channel.call(AGENT_ADD, {"annotations": list(notes)}))

    async def reload(self, *, meanwhile: Callable[[], None] | None = None, outcome: str = "ok") -> None:
        """Reload, with ``meanwhile`` run between the two loads."""
        plugins: Any = self.core.plugins  # type: ignore[attr-defined]
        activate = plugins._activate

        async def activating(load: Any) -> Any:
            plugins._activate = activate
            if meanwhile is not None:
                meanwhile()
            return await activate(load)

        plugins._activate = activating
        before = module("interfaces.service") if outcome == "ok" else None
        await reload(self.core)
        assert plugins.report.outcome == outcome, plugins.report.error
        assert sys.modules.get("kelpye_core_plugins.annotations.interfaces.service") is not before


@asynccontextmanager
async def started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)
    config = tmp_path / "config"
    config.mkdir(mode=0o700)
    write(config / "init.py", INIT)
    root = workspace(tmp_path)
    location = file(root, "m.py", "def f(x):\n    return x\n")
    file(root, "o.txt", "one\ntwo\n")
    c = await start_core(config_dir=config)
    d = Driver(await c.attach(HELLO))
    try:
        api = user_api(c)
        b = await api.buffers.open(location)
        client(api).view.show(b)
        yield Env(c, d, config, b, await attached(c, d))
    finally:
        await d.close()
        await c.close()


@pytest.fixture
def notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reloads_plugins: None) -> Any:
    return started(tmp_path, monkeypatch)


@async_test
async def test_an_ended_sessions_notes_follow_their_text_and_keep_their_label(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"), note("two", "o.txt"))
        label, ids = e.channel.label, [p.id for p in e.annotations.placed()]
        await e.channel.close()
        await until(lambda: e.annotations.origins()[0].ended)
        await e.reload(meanwhile=lambda: insert(e.code, "# new\n"))
        assert [p.id for p in e.annotations.placed()] == ids and not e.stale()
        assert e.placed()["return x"].range == Range(Position(2, 4), Position(2, 12))
        [state] = e.annotations.origins()
        assert state.origin.label == label and state.visible and state.ended
        later = await attached(e.core, e.d)
        assert later.label != label and ok(await later.call(AGENT_LIST, {}))["annotations"] == []
        added = ok(await later.call(AGENT_ADD, {"annotations": [note("def f")]}))
        assert added["annotations"][0]["id"] not in ids


@async_test
async def test_a_live_session_goes_on_with_its_own(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"))
        await e.reload()
        assert len(ok(await e.channel.call(AGENT_LIST, {}))["annotations"]) == 1
        assert not e.annotations.origins()[0].ended


@async_test
async def test_a_file_closed_meanwhile_is_found_when_opened_again(notes: Any) -> None:
    async with notes as e:
        await e.add(note("two", "o.txt"))
        other = e.api.buffers.get(e.placed()["two"].buffer)
        location = other.location
        await e.reload(meanwhile=lambda: e.api.buffers.close(other))
        assert e.stale() == {"two": "closed"}
        await e.api.buffers.open(location)
        await until(lambda: not e.stale())


@async_test
async def test_a_rolled_back_reload_and_one_without_the_plugin_lose_nothing(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"))
        write(e.config / "init.py", INIT + "    raise RuntimeError('no')\n")
        await e.reload(outcome="rolled back")
        assert list(e.placed()) == ["return x"]
        write(e.config / "init.py", "def activate(api):\n    pass\n")
        await reload(e.core)
        write(e.config / "init.py", INIT)
        await reload(e.core)
        assert list(e.placed()) == ["return x"] and not e.stale()


@async_test
async def test_what_cant_be_read_is_reported_and_dropped(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"))
        await e.reload(meanwhile=lambda: e.core.plugins._kept.update({PLUGIN: b'{"seq": "x"}'}))
        assert e.annotations.placed() == []
        assert any("are lost" in n.text for n in e.api.notifications.history())


@async_test
async def test_one_note_that_cant_be_kept_loses_no_other(notes: Any) -> None:
    async with notes as e:
        path = Path(e.code.location.path.parent, os.fsdecode(b"caf\xe9"), "x.py")
        path.parent.mkdir()
        path.write_text("zzz\n")
        odd = await e.api.buffers.open(Location(LOCAL, PurePosixPath(path)))
        await e.add(note("return x"), {"selector": {"kind": "quote", "exact": "zzz", "buffer": odd.name}, "body": "why"})
        assert len(e.placed()) == 2
        await e.reload()
        assert list(e.placed()) == ["return x"]
        assert any("1 of 2 notes are lost" in n.text for n in e.api.notifications.history())


@async_test
async def test_a_clear_answered_after_a_reload_says_it_did_nothing(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"))
        ok(await (await attached(e.core, e.d)).call(AGENT_ADD, {"annotations": [note("def f")]}))
        clearing = asyncio.create_task(e.api.commands.run(annotations_clear.name, view=client(e.api).layout.active))
        await until(lambda: client(e.api).prompt.active is not None)
        await e.reload()
        layout: Any = client(e.api).layout
        layout.focus(layout.prompt_view)  # from the Init Report
        await e.d.type("all")
        await e.d.press("RET")
        with pytest.raises(ValueError, match="try again"):
            await clearing
        assert len(e.placed()) == 2


@async_test
async def test_hidden_notes_stay_hidden(notes: Any) -> None:
    async with notes as e:
        await e.add(note("return x"))
        e.annotations.set_visible(e.annotations.origins()[0].origin.key, False)
        await e.reload()
        assert not e.annotations.origins()[0].visible


@async_test
async def test_an_add_caught_by_a_reload_fails_rather_than_vanish(notes: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async with notes as e:
        resolver, gate, reached = module("implementations.resolve").Resolver, asyncio.Event(), asyncio.Event()
        resolve = resolver.resolve

        async def slow(*args: Any) -> Any:
            reached.set()
            await gate.wait()
            return await resolve(*args)

        monkeypatch.setattr(resolver, "resolve", slow)
        adding = asyncio.create_task(e.channel.call(AGENT_ADD, {"annotations": [note("return x")]}))
        await reached.wait()
        await e.reload()
        gate.set()
        assert "try again" in error(await adding) and e.annotations.placed() == []


@async_test
async def test_the_live_walkthrough_goes_on_where_it_was(notes: Any) -> None:
    async with notes as e:
        ok(await e.channel.call(AGENT_WALKTHROUGH, {"title": "Tour", "steps": [note("def f"), note("return x")]}))
        await e.d.press("] w")
        await e.reload()
        await e.d.press("q")  # the Init Report

        def current() -> int | None:
            names = module("interfaces"), module("interfaces.service")
            return e.api.service(names[1].WalkthroughControl, at=names[0].WALKTHROUGH).state.current  # type: ignore[no-any-return]

        assert current() == 2 and "Tour" in screen(e.d)
        await e.d.press("[ w")
        assert current() == 1
        await e.api.commands.run(annotations_walkthrough_stop.name)
        assert e.annotations.placed() == []
