"""The ``trail`` source: Buffers the user went to, newest first, as links."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from kelpye.interfaces.runtime.content import Lines
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.llmcontext.interfaces import TRAIL_LENGTH
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Priority, Reason
from tests.unit.interfaces.harness import async_test, file
from tests.unit.kelpye_core_plugins.llmcontext.helpers import entries, env


def length(n: int) -> Callable[[UserApi], None]:
    def then(api: UserApi) -> None:
        api.values.set(TRAIL_LENGTH, n)

    return then


@async_test
async def test_recent_buffers_newest_first_without_the_current_one(tmp_path: Path) -> None:
    async with env(tmp_path, then=length(2)) as e:
        other = await e.api.buffers.open(file(e.root, "other.txt", "o\n"))
        notes = e.api.buffers.create("notes", text="n")
        for b in (other, notes, e.buffer):
            e.view.show(b)
        await e.settle()
        trail = entries(await e.build(), Reason.TRAIL)
        assert [x.title for x in trail] == ["notes", "other.txt"]
        assert all(x.inclusion is Inclusion.LINKED and x.priority is Priority.LOW for x in trail)


@async_test
async def test_closed_buffers_drop_out_and_position_comes_from_a_view(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        notes = e.api.buffers.create("notes", text="a\nb\nc\n")
        other = await e.api.buffers.open(file(e.root, "other.txt", "o\n"))
        e.view.show(notes)
        e.view.show(other)
        e.view.show(e.buffer)
        client = e.api.active_client()
        assert client is not None
        side = client.layout.split(e.view, focus=False)
        side.show(notes)
        e.api.buffers.close(other)
        await e.settle()
        trail = entries(await e.build(), Reason.TRAIL)
        titles = [x.title for x in trail]
        assert titles[0] == "notes line 1" and not [t for t in titles if "other.txt" in t]
        assert trail[0].target.lines == Lines(1, 1)


@async_test
async def test_off_at_zero_and_agents_moves_are_not_the_users(tmp_path: Path) -> None:
    async with env(tmp_path, then=length(0)) as e:
        e.view.show(e.api.buffers.create("notes", text="n"))
        e.view.show(e.buffer)
        assert not entries(await e.build(), Reason.TRAIL)
    async with env(tmp_path / "2") as e:
        agent = e.api.child("t-agent", label="agent:t#1", agent_session=True)
        with agent.acting():
            e.view.show(e.api.buffers.create("agent-notes", text="n"))
            e.view.show(e.buffer)
        await e.settle()
        assert "agent-notes" not in [x.title for x in entries(await e.build(), Reason.TRAIL)]
