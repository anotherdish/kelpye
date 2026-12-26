"""Questions about a note: to the session that placed it, else the current one,
else a new one the user agrees to."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo
from kelpye_core_plugins.annotations.interfaces.commands import annotations_ask
from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUp, FollowUps
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Origin
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.helpers import note
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env


async def placed(e: Env, by: AgentSessionInfo | None = None) -> None:
    origin = Origin.of_session(by) if by is not None else Origin("t-gone", "agent:gone#1")
    await e.api.service(Annotations).add(origin, [note(body="x comes back")], view=e.code)
    client(e.api).layout.focus(e.code)
    e.at(1, 6)


@async_test
async def test_it_goes_to_the_one_that_placed_the_note_with_the_note_and_the_code(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        info, author = await e.new()
        await e.new()
        await placed(e, info)
        await e.run(annotations_ask.name, e.code, question="why x?")
        await until(lambda: "why x?" in e.typed())
        assert client(e.api).layout.active.buffer is author.buffer
        text = e.typed()
        assert "In m.py:2: why x?" in text and "x comes back" in text and "return x" in text


@async_test
async def test_with_its_author_gone_it_goes_to_the_current_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        _, current = await e.new()
        await placed(e)
        await e.run(annotations_ask.name, e.code, question="why x?")
        await until(lambda: "why x?" in e.typed())
        assert client(e.api).layout.active.buffer is current.buffer


@async_test
async def test_it_is_the_current_one_where_the_code_is_wherever_it_was_asked(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        _, current = await e.new()
        await placed(e)
        (tmp_path / "other").mkdir()
        c = client(e.api)
        c.set_workspace(await e.api.workspaces.open(Location(LOCAL, tmp_path / "other")))
        popup = c.layout.open(e.api.buffers.create(name="t-popup"))
        [note_] = e.api.service(Annotations).placed(buffer=e.code.buffer)
        ctx = SimpleNamespace(has_client=True, view=popup, layout=c.layout, prompt=c.prompt)
        await e.api.service(FollowUps).ask(ctx, FollowUp(note_.origin, "why x?", note_, view=e.code, client=None, cause=None))  # type: ignore[arg-type]
        await until(lambda: "why x?" in e.typed())
        assert c.layout.active.buffer is current.buffer and len(e.starts()) == 1


@pytest.mark.parametrize("agreed", [True, False])
@async_test
async def test_with_none_running_the_user_is_asked_first(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agreed: bool) -> None:
    async with env(monkeypatch, tmp_path) as e:
        await placed(e)
        asking = asyncio.create_task(e.run(annotations_ask.name, e.code, question="why x?"))
        await until(lambda: client(e.api).prompt.active is not None)
        await e.d.type("yes" if agreed else "no")
        await e.d.press("RET")
        await asking
        if agreed:
            await until(lambda: len(e.starts()) == 1)
            assert "why x?" in e.starts()[0]["argv"][-1]
        else:
            assert not e.starts()
