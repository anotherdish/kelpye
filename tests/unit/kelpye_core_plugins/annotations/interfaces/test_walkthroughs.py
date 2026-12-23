"""``Walkthroughs`` and ``WalkthroughControl``: starting a Walkthrough as a
run of ``WALKTHROUGH``, stepping it (keys, outline, commands), replacing
and stopping it, and the events it emits."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.events import ActivityEnded
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins.annotations.interfaces import OUTLINE, WALKTHROUGH
from kelpye_core_plugins.annotations.interfaces.commands import annotations_walkthrough_goto
from kelpye_core_plugins.annotations.interfaces.service import (
    WalkthroughControl,
    WalkthroughEnded,
    WalkthroughEndReason,
    WalkthroughStepped,
)
from tests.unit.interfaces.harness import async_test, logged, prompted
from tests.unit.interfaces.ui.ui_helpers import client
from tests.unit.kelpye_core_plugins.annotations.helpers import ORIGIN, OTHER_ORIGIN, Env, draft, env, note, quote


def control(e: Env) -> WalkthroughControl:
    return e.api.service(WalkthroughControl, at=WALKTHROUGH)


def live(e: Env) -> bool:
    try:
        control(e)
    except ServiceUnavailable:
        return False
    return True


def outline_view(e: Env):  # noqa: ANN201
    return next(v for v in client(e.api).layout.views() if v.buffer.type.is_a(OUTLINE))


async def start(e: Env, origin=ORIGIN, d=None):  # noqa: ANN001, ANN201
    return await e.walkthroughs.start(origin, d or draft(), client=client(e.api), view=e.view)


@async_test
async def test_start_shows_the_outline_and_step_one(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        state = await start(e)
        assert state.id.startswith("walkthrough#") and state.current == 1 and len(state.steps) == 2
        assert [p.step for p in state.steps] == [1, 2] and all(p.walkthrough == state.id for p in state.steps)
        assert e.view.selections.main.head == Position(0, 0)
        outline = outline_view(e)
        assert outline.buffer.text.line(0) == "Tour"
        assert outline.buffer.text.line(2).startswith("▶ 1.")
        assert client(e.api).view is e.view  # the outline doesn't take focus
        assert client(e.api).layout.region_of(outline) is Region.RIGHT
        [stepped] = logged(e.api, WalkthroughStepped)
        assert (stepped.event.walkthrough, stepped.event.step) == (state.id, 1)


@async_test
async def test_activity_keys_step_from_any_view(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await start(e)
        await e.d.press("] w")
        assert control(e).state.current == 2 and e.view.selections.main.head == Position(4, 0)
        await e.d.press("[ w")
        assert control(e).state.current == 1
        with pytest.raises(ValueError, match="no step 3"):
            await control(e).go(client(e.api), 3)


@async_test
async def test_outline_keys(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await start(e)
        outline = outline_view(e)
        client(e.api).layout.focus(outline)
        await e.d.press("n")
        assert control(e).state.current == 2
        await e.d.press("p")
        assert control(e).state.current == 1
        for _ in range(4):  # the title and a blank line, then two lines a step
            await e.d.press("j")
        await e.d.press("RET")
        assert control(e).state.current == 2
        assert e.view.selections.main.head == Position(4, 0)  # shown in the View worked in
        client(e.api).layout.focus(outline)
        await e.d.press("q")
        await asyncio.sleep(0.05)
        assert not live(e)


@async_test
async def test_without_a_live_walkthrough_its_commands_are_unavailable(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        with pytest.raises(Exception, match="walkthrough"):
            await e.api.commands.run(annotations_walkthrough_goto.with_args(step=1))


@async_test
async def test_the_same_origin_replaces_silently(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        first = await start(e)
        second = await start(e, d=draft(note(quote("def g")), title="Again"))
        assert second.id != first.id and control(e).state.id == second.id
        ended = logged(e.api, WalkthroughEnded)
        assert [(r.event.walkthrough, r.event.reason) for r in ended] == [(first.id, WalkthroughEndReason.REPLACED)]
        assert all(p.walkthrough == second.id for p in e.annotations.placed())


@async_test
async def test_another_origin_asks_the_user_and_no_keeps_the_live_one(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        first = await start(e)
        task = asyncio.create_task(start(e, OTHER_ORIGIN))
        await prompted(e.api)
        prompt = client(e.api).prompt.active
        assert prompt is not None and "agent:u#2" in prompt.label and "Replace" in prompt.label
        await e.d.type("no")
        await e.d.press("RET")
        with pytest.raises(ValueError, match="kept the live"):
            await task
        assert control(e).state.id == first.id


@async_test
async def test_stop_removes_the_steps_and_the_outline(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        state = await start(e)
        [extra] = await e.add()
        control(e).quit()
        await asyncio.sleep(0.05)
        assert [p.id for p in e.annotations.placed()] == [extra.id]
        assert not any(v.buffer.type.is_a(OUTLINE) for v in client(e.api).layout.views())
        assert [r.event.reason for r in logged(e.api, WalkthroughEnded)] == [WalkthroughEndReason.STOPPED]
        assert [r.event.run for r in logged(e.api, ActivityEnded)] == [state.id]


@async_test
async def test_steps_cannot_be_removed_one_by_one(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        state = await start(e)
        assert e.annotations.remove(ORIGIN.owner, [state.steps[0].id]) == ()


@async_test
async def test_a_walkthrough_is_all_or_nothing(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        from kelpye_core_plugins.annotations.interfaces.service import Unresolvable

        with pytest.raises(Unresolvable):
            await start(e, d=draft(note(quote("def f")), note(quote("missing"))))
        assert not live(e)
