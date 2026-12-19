"""Pointer input (``ui.focusable``, keymap.py step 2): a mouse-1 press
focuses the focusable View it hits, then runs as its key there; each
button's drags and release go to the View its press hit.
"""

from __future__ import annotations

import dataclasses

import pytest

from kelpye.interfaces.runtime.events import KeyInput, ViewFocused
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Mouse, MouseKind, ViewFrame, WindowFocus
from kelpye.interfaces.ui.embed import Asset, EmbedInstance, EmbedKind, Page
from kelpye.interfaces.ui.keymap import KeyBind, Pending
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import HELLO, Driver, async_test, core, logged, view
from tests.unit.interfaces.ui.ui_helpers import client, recorder

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})


async def two_views(api: UserApi, d: Driver) -> tuple[View, View, ViewFrame, ViewFrame]:
    """The active View and another beside it, both drawn: no Keymap binds a mouse key in either."""
    v = view(api)
    other = client(api).layout.split(v, focus=False)
    await d.send(WindowFocus(True))
    vf, of = d.view_frame(v.id), d.view_frame(other.id)
    assert vf is not None and of is not None
    return v, other, vf, of


def press(vf: ViewFrame, *, button: int = 1, clicks: int = 1) -> Mouse:
    return Mouse(MouseKind.PRESS, vf.area.top, vf.area.left + vf.gutter_width, button=button, clicks=clicks)


@pytest.mark.parametrize("clicks", [1, 2, 3])
@async_test
async def test_a_mouse_1_press_focuses_the_view_as_the_user(clicks: int) -> None:
    async with core() as (api, d):
        assert d is not None
        _, other, _, of = await two_views(api, d)
        await d.send(press(of, clicks=clicks))
        assert client(api).layout.active is other
        focused = logged(api, ViewFocused)[-1]
        assert focused.event.view == other.id and focused.source == "user"
        records = api.events.recent(limit=10**6)
        at = records.index(focused)
        assert any(isinstance(r.event, KeyInput) for r in records[at:])  # the press still runs as its key


@pytest.mark.parametrize("m", [
    pytest.param(lambda vf: Mouse(MouseKind.WHEEL_DOWN, vf.area.top, vf.area.left), id="wheel"),
    pytest.param(lambda vf: Mouse(MouseKind.DRAG, vf.area.top, vf.area.left, button=1), id="drag"),
    pytest.param(lambda vf: Mouse(MouseKind.RELEASE, vf.area.top, vf.area.left, button=1), id="release"),
    pytest.param(lambda vf: press(vf, button=2), id="mouse-2"),
    pytest.param(lambda vf: press(vf, button=3), id="mouse-3"),
])
@async_test
async def test_other_mouse_input_never_focuses(m) -> None:  # type: ignore[no-untyped-def]
    async with core() as (api, d):
        assert d is not None
        v, _, _, of = await two_views(api, d)
        await d.send(m(of))
        assert client(api).layout.active is v


@async_test
async def test_a_press_on_the_active_view_publishes_no_view_focused() -> None:
    async with core() as (api, d):
        assert d is not None
        _, _, vf, _ = await two_views(api, d)
        before = len(logged(api, ViewFocused))
        await d.send(press(vf))
        assert len(logged(api, ViewFocused)) == before


@pytest.mark.parametrize("button", [1, 2, 3])
@async_test
async def test_a_drag_and_release_stay_with_the_view_the_press_hit(button: int) -> None:
    async with core() as (api, d):
        assert d is not None
        runs = recorder(api, "t-record")
        api.keymap.bind(KeyBind(f"<mouse-{button}-drag>", "t-record"), KeyBind(f"<mouse-{button}-release>", "t-record"))
        v, other, vf, of = await two_views(api, d)
        await d.send(press(vf, button=button))
        await d.send(Mouse(MouseKind.DRAG, of.area.top, of.area.left + 1, button=button))
        await d.send(Mouse(MouseKind.DRAG, -5, -5, button=button))  # off the window
        await d.send(Mouse(MouseKind.RELEASE, of.area.top, of.area.left + 1, button=button))
        assert [r.mouse.view.id for r in runs if r.mouse is not None] == [v.id, v.id, v.id]
        assert all(r.mouse is not None and r.mouse.pos is not None for r in runs)
        assert client(api).layout.active is v
        await d.send(Mouse(MouseKind.DRAG, of.area.top, of.area.left + 1, button=button))  # no press: under it
        assert runs[-1].mouse is not None and runs[-1].mouse.view.id == other.id


@async_test
async def test_a_drag_after_its_press_view_closed_goes_nowhere() -> None:
    async with core() as (api, d):
        assert d is not None
        runs = recorder(api, "t-record")
        api.keymap.bind(KeyBind("<mouse-3-drag>", "t-record"), KeyBind("<mouse-3-release>", "t-record"))
        _, other, vf, of = await two_views(api, d)
        await d.send(press(of, button=3))
        client(api).layout.close(other)
        await d.send(Mouse(MouseKind.DRAG, vf.area.top, vf.area.left + 1, button=3))
        await d.send(Mouse(MouseKind.RELEASE, vf.area.top, vf.area.left + 1, button=3))
        assert runs == []


@async_test
async def test_a_press_in_another_view_ends_pass_through() -> None:
    async with core(hello=EMBEDS) as (api, d):
        assert d is not None
        v, other, _, of = await two_views(api, d)
        e = api.embed(Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="page", keys=True))
        v.set_embed(e)
        kb = client(api).keyboard
        kb.pass_through(EmbedInstance(e.id, v.id))
        await d.send(press(of))
        assert kb.passing_through is None and client(api).layout.active is other


@async_test
async def test_a_press_in_another_view_clears_a_pending_prefix() -> None:
    async with core() as (api, d):
        assert d is not None
        recorder(api, "t-record")
        api.keymap.bind(KeyBind("C-x a", "t-record"))
        _, other, _, of = await two_views(api, d)
        kb = client(api).keyboard
        await d.press("C-x")
        assert kb.pending.keys
        await d.send(press(of))
        assert kb.pending == Pending() and client(api).layout.active is other
