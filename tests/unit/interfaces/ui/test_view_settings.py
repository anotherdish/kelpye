"""The View Settings ``ui.show_mode_line``, ``ui.focusable`` and
``ui.dedicated`` (ui/view.py, core_settings.py), and ``ViewSwitched``.
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.core_settings import DEDICATED, FOCUSABLE, SHOW_MODE_LINE
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import ViewClosed, ViewFocused, ViewSwitched
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.client import Mouse, MouseKind, ViewFrame
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import AtCorner, Corner, Direction, ViewDedicated, ViewId
from tests.unit.interfaces.harness import Driver, async_test, cmd, core, logged, register, view
from tests.unit.interfaces.ui.ui_helpers import agent, client, start_prompt, until

TOP_RIGHT = AtCorner(Corner.TOP_RIGHT)
TEXT = "\n".join(f"line {i}" for i in range(100))


def drawn(d: Driver, view: ViewId) -> ViewFrame | None:
    """``view``'s ViewFrame in the newest Frame; None before the first Frame."""
    return d.view_frame(view) if d.frame is not None else None


def bar_text(d: Driver) -> str:
    assert d.frame is not None
    return "\n".join("".join(r.text for r in bar.runs) for bar in d.frame.bars)


# --- ui.show_mode_line ----------------------------------------------------------------------------


@async_test
async def test_show_mode_line_false_gives_the_mode_line_row_to_text():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        v.show(api.buffers.create("b", text=TEXT))
        await until(lambda: (vf := drawn(d, v.id)) is not None and vf.mode_line is not None
                    and d.lines(v.id)[:1] == ["line 0"])
        rows = len(d.lines(v.id))
        api.in_scope(v).values.set(SHOW_MODE_LINE, False)
        await until(lambda: (vf := drawn(d, v.id)) is not None and vf.mode_line is None)
        assert len(d.lines(v.id)) == rows + 1


@pytest.mark.security
@async_test
async def test_a_labelled_view_without_a_mode_line_keeps_a_label_row():
    async with core() as (api, d):
        assert d is not None
        layout = client(api).layout
        with agent(api, label="Agent-T").acting():
            opened = layout.open(api.buffers.create("b", text=TEXT), focus=False)
        api.in_scope(opened).values.set(SHOW_MODE_LINE, False)
        await until(lambda: (vf := drawn(d, opened.id)) is not None and vf.mode_line is None)
        await until(lambda: "Agent-T" in bar_text(d))


# --- ui.focusable ---------------------------------------------------------------------------------


@async_test
async def test_focus_of_an_unfocusable_view_raises():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        u = layout.split(v, focus=False)
        api.in_scope(u).values.set(FOCUSABLE, False)
        with pytest.raises(ValueError):
            layout.focus(u)
        assert layout.active.id == v.id


@async_test
async def test_open_split_and_float_with_focus_leave_focus_for_an_unfocusable_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        api.in_scope(b).values.set(FOCUSABLE, False)
        opened = layout.open(b, beside=v, focus=True)
        assert layout.active.id == v.id
        layout.split(opened, focus=True)
        assert layout.active.id == v.id
        layout.float(b, TOP_RIGHT, max_width=5, max_height=5, focus=True)
        assert layout.active.id == v.id


@async_test
async def test_neighbor_skips_unfocusable_views():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        u = layout.open(api.buffers.create("u"), beside=v, side=Direction.RIGHT, focus=False)
        api.in_scope(u).values.set(FOCUSABLE, False)
        assert layout.neighbor(v, Direction.RIGHT) is None
        w = layout.open(api.buffers.create("w"), beside=u, side=Direction.RIGHT, focus=False)
        n = layout.neighbor(v, Direction.RIGHT)
        assert n is not None and n.id == w.id
        n = layout.neighbor(w, Direction.LEFT)
        assert n is not None and n.id == v.id


@async_test
async def test_the_active_view_becoming_unfocusable_moves_focus_to_the_last_active_focusable_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v, focus=True)
        assert layout.active.id == w.id
        api.in_scope(w).values.set(FOCUSABLE, False)
        await until(lambda: layout.active.id == v.id)
        assert logged(api, ViewFocused)[-1].event.view == v.id


@async_test
async def test_showing_an_unfocusable_buffer_in_the_active_view_moves_focus():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v, focus=True)
        b = api.buffers.create("b")
        api.in_scope(b).values.set(FOCUSABLE, False)
        w.show(b)
        await until(lambda: layout.active.id == v.id)


@async_test
async def test_an_unfocusable_view_draws_no_cursor():
    """With no focusable View in the tree, an unfocusable one stays active,
    but draws no cursor."""
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        await until(lambda: d.frame is not None and d.frame.cursor is not None)
        api.in_scope(v).values.set(FOCUSABLE, False)
        await until(lambda: d.frame is not None and d.frame.cursor is None)
        assert client(api).layout.active.id == v.id


@async_test
async def test_close_refuses_to_leave_the_tree_without_a_focusable_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        bar = api.buffers.create("bar", listed=False)
        api.in_scope(bar).values.set(FOCUSABLE, False)
        layout.open(bar, beside=None, side=Direction.UP, focus=False)
        with pytest.raises(ValueError):
            layout.close(v)
        assert layout.active.id == v.id


@async_test
async def test_mouse_keys_on_an_unfocusable_view_resolve_at_it():
    clicked: list[str] = []

    def setup(api):
        def t_click(ctx: CommandContext) -> None:
            assert ctx.mouse is not None
            clicked.append(ctx.mouse.view.id)

        register(api, t_click, "t-click")

    async with core(setup) as (api, d):
        assert d is not None
        layout, v = client(api).layout, view(api)
        u = layout.open(api.buffers.create("u", text="x"), beside=v, side=Direction.RIGHT, focus=False)
        api.in_scope(u).values.set(FOCUSABLE, False)
        api.in_scope(u).keymap.bind(KeyBind("<mouse-1>", cmd("t-click")))
        await until(lambda: drawn(d, u.id) is not None)
        vf = d.view_frame(u.id)
        assert vf is not None
        await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left + vf.gutter_width, button=1))
        assert clicked == [u.id]
        assert layout.active.id == v.id


@async_test
async def test_the_prompt_view_ignores_focusable_and_dedicated():
    async with core() as (api, _):
        api.in_scope(PROMPT).values.set(FOCUSABLE, False)
        api.in_scope(PROMPT).values.set(DEDICATED, True)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        assert client(api).layout.active.prompt
        client(api).prompt.cancel()
        await task
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Again: "))
        assert client(api).layout.active.prompt
        client(api).prompt.cancel()
        await task


# --- ui.dedicated ---------------------------------------------------------------------------------


@async_test
async def test_show_of_another_buffer_in_a_dedicated_view_raises_naming_who_dedicated_it():
    async with core() as (api, _):
        v = view(api)
        shown = v.buffer
        api.in_scope(v).values.set(DEDICATED, True)
        with pytest.raises(ViewDedicated) as raised:
            v.show(api.buffers.create("other"))
        assert isinstance(raised.value, ValueError)
        assert raised.value.view == v.id and raised.value.provenance.source == "user"
        assert v.buffer.id == shown.id


@async_test
async def test_show_of_its_own_buffer_in_a_dedicated_view_does_nothing():
    async with core() as (api, _):
        v = view(api)
        api.in_scope(v).values.set(DEDICATED, True)
        v.show(v.buffer)
        assert not [r for r in logged(api, ViewSwitched) if r.event.view == v.id]


@async_test
async def test_a_dedicated_view_closes_with_its_buffer():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        dedicated = layout.open(b, beside=v, focus=False)
        api.in_scope(dedicated).values.set(DEDICATED, True)
        api.buffers.close(b)
        assert [x.id for x in layout.views()] == [v.id]
        assert any(r.event.view == dedicated.id for r in logged(api, ViewClosed))


@async_test
async def test_the_last_tree_view_switches_when_its_buffer_closes_even_if_dedicated():
    async with core() as (api, _):
        v = view(api)
        b = api.buffers.create("b")
        v.show(b)
        api.in_scope(v).values.set(DEDICATED, True)
        api.buffers.close(b)
        assert [x.id for x in client(api).layout.views()] == [v.id]
        assert v.buffer.id != b.id


@async_test
async def test_the_last_focusable_tree_view_switches_when_its_buffer_closes_even_if_dedicated():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        bar = api.buffers.create("bar", listed=False)
        api.in_scope(bar).values.set(FOCUSABLE, False)
        layout.open(bar, beside=None, side=Direction.UP, focus=False)
        b = api.buffers.create("b")
        v.show(b)
        api.in_scope(v).values.set(DEDICATED, True)
        api.buffers.close(b)
        assert v.id in [x.id for x in layout.views()] and v.buffer.id != b.id


# --- ViewSwitched ----------------------------------------------------------------------------------


@async_test
async def test_show_publishes_view_switched_at_the_new_path():
    async with core() as (api, _):
        v = view(api)
        before = v.buffer
        other = api.buffers.create("other")
        v.show(other)
        [rec] = [r for r in logged(api, ViewSwitched) if r.event.view == v.id]
        assert (rec.event.previous, rec.event.buffer) == (before.id, other.id)
        assert rec.event.scope == v.scope_path


@async_test
async def test_showing_the_shown_buffer_publishes_no_view_switched():
    async with core() as (api, _):
        v = view(api)
        v.show(v.buffer)
        assert not [r for r in logged(api, ViewSwitched) if r.event.view == v.id]


@async_test
async def test_the_switch_when_a_buffer_closes_publishes_view_switched():
    async with core() as (api, _):
        v = view(api)
        b = api.buffers.create("b")
        v.show(b)
        api.buffers.close(b)
        last = [r.event for r in logged(api, ViewSwitched) if r.event.view == v.id][-1]
        assert last.previous == b.id and last.buffer == v.buffer.id


@async_test
async def test_the_prompt_view_publishes_no_view_switched():
    async with core() as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        prompt_view = client(api).layout.active
        assert prompt_view.prompt
        client(api).prompt.cancel()
        await task
        await start_prompt(api, lambda ctx: ctx.prompt.read_text("Again: "))
        client(api).prompt.cancel()
        assert not [r for r in logged(api, ViewSwitched) if r.event.view == prompt_view.id]
