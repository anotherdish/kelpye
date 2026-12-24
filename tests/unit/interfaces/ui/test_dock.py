"""Docks (ui/view.py Layout, Region, Dock; core_settings ui.region and
ui.dock.*.size): MAIN's tree with LEFT, RIGHT and BOTTOM docks around it."""

from __future__ import annotations

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import Rect, Resize
from kelpye.interfaces.ui.view import (
    AtCorner,
    AtPosition,
    Cells,
    Container,
    Corner,
    Direction,
    Dock,
    Flex,
    Leaf,
    Mode,
    Region,
)
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt


async def area(d, v) -> Rect | None:
    await d.press("C-c z")  # any input, to wait for a Frame
    vf = d.view_frame(v.id)
    return vf.area if vf is not None else None


async def window(d, columns: int, rows: int) -> None:
    await d.send(Resize(columns, rows, 8.0, 16.0))


# --- settings ----------------------------------------------------------------------


def test_region_defaults_to_main_and_is_read_at_a_buffer():
    assert cs.REGION.default is Region.MAIN and cs.REGION.read_at == "buffer"


def test_dock_sizes_default_to_40_80_and_15_and_are_read_globally():
    assert [s.default for s in cs.DOCK_SIZE.values()] == [40, 80, 15]
    assert list(cs.DOCK_SIZE) == [Region.LEFT, Region.RIGHT, Region.BOTTOM]
    assert all(s.read_at == "global" for s in cs.DOCK_SIZE.values())


@pytest.mark.parametrize("bad", [0, -1, True, 2.5, "40", 100_000])
def test_a_dock_size_is_a_positive_int(bad):
    for s in cs.DOCK_SIZE.values():
        assert s.validate is not None
        with pytest.raises(ValueError):
            s.validate(bad)


def test_region_takes_its_names():
    assert cs.REGION.validate is not None and cs.REGION.validate("right") is Region.RIGHT
    with pytest.raises(ValueError):
        cs.REGION.validate("top")


# --- opening -----------------------------------------------------------------------


@async_test
async def test_a_dock_is_made_by_the_first_view_opened_in_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        assert layout.docks() == []
        panel = layout.open(api.buffers.create("panel"), region=Region.LEFT)
        assert layout.docks() == [Dock(Region.LEFT, Cells(40), True, Container(Mode.SPLIT_V, (Leaf(panel.id),),
                                                                                 (Flex(),)))]
        assert layout.root == Leaf(v.id)  # MAIN is untouched
        assert layout.region_of(panel) is Region.LEFT and layout.region_of(v) is Region.MAIN
        assert layout.active is panel


@async_test
async def test_views_lists_main_then_left_right_and_bottom():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), region=Region.BOTTOM)
        r = layout.open(api.buffers.create("r"), region=Region.RIGHT)
        left = layout.open(api.buffers.create("l"), region=Region.LEFT)
        w = layout.split(v)
        assert [x.id for x in layout.views()] == [v.id, w.id, left.id, r.id, b.id]
        assert [d.region for d in layout.docks()] == [Region.LEFT, Region.RIGHT, Region.BOTTOM]


@async_test
async def test_a_buffer_opens_in_its_ui_region():
    async with core() as (api, _):
        layout = client(api).layout
        panel_type = BufferType("t-panel", "Panel", parent=TEXT)
        api.register_buffer_type(panel_type)
        api.in_scope(panel_type).values.set(cs.REGION, Region.BOTTOM)
        v = layout.open(api.buffers.create("p", type=panel_type))
        assert layout.region_of(v) is Region.BOTTOM
        own = api.buffers.create("own")
        api.in_scope(own).values.set(cs.REGION, Region.RIGHT)
        assert layout.region_of(layout.open(own)) is Region.RIGHT
        assert layout.region_of(layout.open(own, region=Region.MAIN)) is Region.MAIN  # the argument wins


@async_test
async def test_a_dock_stacks_its_views_in_open_order_and_after_a_beside_in_it():
    async with core() as (api, _):
        layout = client(api).layout
        a = layout.open(api.buffers.create("a"), region=Region.RIGHT)
        b = layout.open(api.buffers.create("b"), region=Region.RIGHT)
        c = layout.open(api.buffers.create("c"), region=Region.RIGHT, beside=a)
        e = layout.open(api.buffers.create("e"), region=Region.RIGHT, beside=a, side=Direction.UP)
        [dock] = layout.docks()
        assert isinstance(dock.root, Container) and dock.root.mode is Mode.SPLIT_V
        assert [x.view for x in dock.root.children if isinstance(x, Leaf)] == [e.id, a.id, c.id, b.id]
        assert sum(f.grow for f in dock.root.flex) == pytest.approx(1)
        bottom = layout.open(api.buffers.create("f"), region=Region.BOTTOM)
        assert layout.docks()[-1].root == Container(Mode.SPLIT_H, (Leaf(bottom.id),), (Flex(),))


@async_test
async def test_a_beside_in_another_region_is_not_used():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        right = layout.open(api.buffers.create("r"), region=Region.RIGHT)
        w = layout.split(v, focus=False)
        layout.focus(w)
        layout.focus(right)
        new = layout.open(api.buffers.create("n"), region=Region.MAIN, beside=right, side=Direction.DOWN)
        assert layout.root == Container(Mode.SPLIT_H, (Leaf(v.id), Container(Mode.SPLIT_V, (Leaf(w.id), Leaf(new.id)),
                                                                              layout.root.children[1].flex, 1)),
                                        layout.root.flex, 1)  # beside MAIN's recent View, w
        other = layout.open(api.buffers.create("o"), region=Region.RIGHT, beside=v, side=Direction.UP)
        [dock] = layout.docks()
        assert isinstance(dock.root, Container) and dock.root.children[-1] == Leaf(other.id)  # last


@async_test
async def test_split_stays_in_the_views_region():
    async with core() as (api, _):
        layout = client(api).layout
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        twin = layout.split(panel, Direction.DOWN)
        assert layout.region_of(twin) is Region.LEFT and twin.buffer is panel.buffer


@async_test
async def test_a_dock_has_no_tabs_or_modes():
    async with core() as (api, _):
        layout = client(api).layout
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        with pytest.raises(ValueError):
            layout.set_mode(panel, Mode.TABBED)
        with pytest.raises(ValueError):
            layout.open_tab(api.buffers.create("t"), beside=panel)


@async_test
async def test_recent_view_is_per_region_and_refuses_a_missing_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v)
        a = layout.open(api.buffers.create("a"), region=Region.RIGHT)
        layout.open(api.buffers.create("b"), region=Region.RIGHT)
        layout.focus(a)
        assert layout.recent_view() is w and layout.recent_view(Region.RIGHT) is a
        with pytest.raises(ValueError):
            layout.recent_view(Region.LEFT)


# --- closing -----------------------------------------------------------------------


@async_test
async def test_the_last_view_closing_removes_its_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        a = layout.open(api.buffers.create("a"), region=Region.BOTTOM)
        b = layout.open(api.buffers.create("b"), region=Region.BOTTOM)
        layout.close(a)
        [dock] = layout.docks()
        assert dock.root == Container(Mode.SPLIT_H, (Leaf(b.id),), (Flex(),))
        layout.close(b)
        assert layout.docks() == [] and layout.active is v
        layout.open(api.buffers.create("c"), region=Region.BOTTOM)
        assert [d.shown for d in layout.docks()] == [True]


@async_test
async def test_main_keeps_a_focusable_view_whatever_the_docks_hold():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        bar = layout.open(api.buffers.create("bar"), side=Direction.UP, size=Flex.fixed(1), focus=False)
        api.in_scope(bar).values.set(cs.FOCUSABLE, False)
        layout.open(api.buffers.create("a"), region=Region.RIGHT)
        with pytest.raises(ValueError):
            layout.close(v)
        with pytest.raises(ValueError):
            layout.move_to_region(v, Region.LEFT)
        assert layout.region_of(v) is Region.MAIN


@async_test
async def test_a_closing_buffer_closes_its_dock_views():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        docked = layout.open(b, region=Region.LEFT)
        main = layout.split(v, focus=False)
        main.show(b)
        api.buffers.close(b)
        assert docked.closed and layout.docks() == []
        assert not main.closed and main.buffer is not b  # MAIN's View shows another


# --- showing and hiding --------------------------------------------------------------


@async_test
async def test_hiding_the_active_views_dock_focuses_main_and_showing_brings_it_back():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.RIGHT)
        layout.set_dock_shown(Region.RIGHT, False)
        assert layout.active is v and layout.docks()[0].shown is False
        assert await area(d, panel) is None
        assert panel in layout.views()  # still in the Layout
        layout.set_dock_shown(Region.RIGHT, True)
        assert layout.docks()[0].shown and layout.active is v
        assert await area(d, panel) is not None


@async_test
async def test_focusing_or_opening_into_a_hidden_dock_shows_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        layout.set_dock_shown(Region.LEFT, False)
        layout.focus(panel)
        assert layout.docks()[0].shown
        layout.set_dock_shown(Region.LEFT, False)
        layout.open(api.buffers.create("q"), region=Region.LEFT, focus=False)
        assert layout.docks()[0].shown and layout.active is v


@async_test
async def test_hiding_a_dock_closes_floats_at_positions_in_it_and_keeps_corner_ones():
    async with core() as (api, _):
        layout = client(api).layout
        panel = layout.open(api.buffers.create("p", text="hello"), region=Region.RIGHT)
        hover = layout.float(api.buffers.create("hover"), AtPosition(panel.id, Position(0, 1)))
        corner = layout.float(api.buffers.create("corner"), AtCorner(Corner.TOP_RIGHT, panel.id))
        layout.set_dock_shown(Region.RIGHT, False)
        assert hover.closed and not corner.closed


@async_test
async def test_set_dock_shown_refuses_main_and_a_missing_dock():
    async with core() as (api, _):
        layout = client(api).layout
        for region in (Region.MAIN, Region.BOTTOM):
            with pytest.raises(ValueError):
                layout.set_dock_shown(region, False)


@async_test
async def test_closing_a_view_never_activates_one_in_a_hidden_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        w = layout.split(v)
        layout.focus(panel)
        layout.focus(w)
        layout.set_dock_shown(Region.LEFT, False)
        layout.close(w)
        assert layout.active is v and not layout.docks()[0].shown


@async_test
async def test_a_prompt_ending_never_restores_focus_into_a_hidden_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("? "))
        layout.set_dock_shown(Region.LEFT, False)
        client(api).prompt.cancel()
        await task
        assert layout.active is v and panel in layout.views()


# --- moving between Regions ----------------------------------------------------------


@async_test
async def test_move_to_region_moves_the_view_and_removes_an_emptied_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v)
        layout.move_to_region(w, Region.BOTTOM)
        assert layout.region_of(w) is Region.BOTTOM and layout.root == Leaf(v.id) and layout.active is w
        layout.move_to_region(w, Region.BOTTOM)  # its own Region: nothing
        layout.set_dock_shown(Region.BOTTOM, False)
        layout.move_to_region(w, Region.LEFT)
        assert [(d.region, d.shown) for d in layout.docks()] == [(Region.LEFT, True)]
        layout.move_to_region(w, Region.MAIN)
        assert layout.docks() == [] and layout.root == Container(Mode.SPLIT_H, (Leaf(v.id), Leaf(w.id)),
                                                                 layout.root.flex)


@async_test
async def test_move_to_region_refuses_a_float():
    async with core() as (api, _):
        layout = client(api).layout
        f = layout.float(api.buffers.create("f"), AtCorner(Corner.TOP_LEFT))
        with pytest.raises(ValueError):
            layout.move_to_region(f, Region.LEFT)
        assert layout.region_of(f) is None and layout.region_of(layout.prompt_view) is None


# --- focus, move, zoom and balance ---------------------------------------------------


@async_test
async def test_neighbor_crosses_into_each_regions_recent_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        left = layout.open(api.buffers.create("l"), region=Region.LEFT)
        r1 = layout.open(api.buffers.create("r1"), region=Region.RIGHT)
        r2 = layout.open(api.buffers.create("r2"), region=Region.RIGHT)
        bottom = layout.open(api.buffers.create("b"), region=Region.BOTTOM)
        layout.focus(r1)
        layout.focus(v)
        assert layout.neighbor(v, Direction.LEFT) is left
        assert layout.neighbor(v, Direction.RIGHT) is r1  # the dock's most recent, not its first or last
        assert layout.neighbor(v, Direction.DOWN) is bottom
        assert layout.neighbor(v, Direction.UP) is None
        assert layout.neighbor(left, Direction.RIGHT) is v and layout.neighbor(r2, Direction.LEFT) is v
        assert layout.neighbor(bottom, Direction.UP) is v
        assert layout.neighbor(bottom, Direction.LEFT) is left and layout.neighbor(bottom, Direction.RIGHT) is r1
        assert layout.neighbor(r1, Direction.DOWN) is r2  # within the dock first


@async_test
async def test_neighbor_skips_hidden_docks():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("l"), region=Region.LEFT)
        layout.open(api.buffers.create("b"), region=Region.BOTTOM, focus=False)
        layout.set_dock_shown(Region.LEFT, False)
        layout.set_dock_shown(Region.BOTTOM, False)
        assert layout.neighbor(v, Direction.LEFT) is None and layout.neighbor(v, Direction.DOWN) is None


@async_test
async def test_move_stays_in_the_dock():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        a = layout.open(api.buffers.create("a"), region=Region.LEFT)
        b = layout.open(api.buffers.create("b"), region=Region.LEFT)
        layout.move(b, Direction.UP)
        layout.move(b, Direction.UP)  # at the dock's edge: nothing
        layout.move(b, Direction.RIGHT)  # across the dock: nothing
        [dock] = layout.docks()
        assert isinstance(dock.root, Container) and [c for c in dock.root.children] == [Leaf(b.id), Leaf(a.id)]
        layout.move(v, Direction.LEFT)  # MAIN's edge: nothing
        assert layout.root == Leaf(v.id)


@async_test
async def test_zoom_and_balance_leave_the_docks():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        w = layout.split(v)
        panel = layout.open(api.buffers.create("p"), region=Region.RIGHT)
        other = layout.open(api.buffers.create("q"), region=Region.RIGHT, size=Flex(0.2))
        flex = layout.docks()[0].root
        layout.balance()
        assert layout.docks()[0].root == flex
        layout.zoom(v)
        assert await area(d, w) is None and await area(d, panel) is not None and await area(d, other) is not None


# --- drawing -----------------------------------------------------------------------


@async_test
async def test_a_dock_is_its_setting_wide_with_a_gap_beside_main():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        await window(d, 200, 24)
        left = layout.open(api.buffers.create("l"), region=Region.LEFT)
        right = layout.open(api.buffers.create("r"), region=Region.RIGHT)
        a, m, r = await area(d, left), await area(d, v), await area(d, right)
        assert a is not None and m is not None and r is not None
        assert (a.left, a.width, m.left, m.width, r.left, r.width) == (0, 40, 41, 78, 120, 80)
        api.values.set(cs.DOCK_RIGHT_SIZE, 20)
        r = await area(d, right)
        assert r is not None and r.width == 20


@async_test
async def test_side_docks_are_clamped_so_main_keeps_a_third_of_the_width():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        right = layout.open(api.buffers.create("r"), region=Region.RIGHT)  # 80 of 80 columns asked
        r = await area(d, right)
        assert r is not None and r.width == 32  # 40%
        left = layout.open(api.buffers.create("l"), region=Region.LEFT)
        a, m, r = await area(d, left), await area(d, v), await area(d, right)
        assert a is not None and m is not None and r is not None
        assert m.width >= 27 and a.width + m.width + r.width + 2 == 80
        assert layout.docks()[1].size == Cells(80)  # the Setting, not the clamp


@async_test
async def test_the_bottom_dock_sits_under_main_only_and_is_clamped_to_40_percent():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        right = layout.open(api.buffers.create("r"), region=Region.RIGHT)
        bottom = layout.open(api.buffers.create("b"), region=Region.BOTTOM)
        b, m, r = await area(d, bottom), await area(d, v), await area(d, right)
        assert b is not None and m is not None and r is not None
        assert (b.left, b.width, b.height) == (m.left, m.width, 23 * 2 // 5) and b.top == m.top + m.height
        assert r.height == 23  # beside MAIN and BOTTOM both
        await window(d, 80, 49)
        b = await area(d, bottom)
        assert b is not None and b.height == 15


# --- routing -------------------------------------------------------------------------


@async_test
async def test_show_buffer_routes_by_region_and_focuses_where_it_is_shown():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.RIGHT)
        doc = api.buffers.create("doc")
        assert layout.show_buffer(doc, view=panel) is v and v.buffer is doc  # from a dock: MAIN's recent View
        assert panel.buffer.name == "p"
        tool = api.buffers.create("tool")
        api.in_scope(tool).values.set(cs.REGION, Region.BOTTOM)
        shown = layout.show_buffer(tool, view=v)
        assert layout.region_of(shown) is Region.BOTTOM and v.buffer is doc
        layout.set_dock_shown(Region.BOTTOM, False)
        assert layout.show_buffer(tool) is shown and layout.docks()[-1].shown


@async_test
async def test_place_from_a_dock_places_a_main_buffer_beside_mains_recent_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        new = layout.place(api.buffers.create("n"), "below", beside=panel)
        assert layout.root == Container(Mode.SPLIT_V, (Leaf(v.id), Leaf(new.id)), layout.root.flex, 1)
        other = layout.place(api.buffers.create("o"), "replace", beside=panel)
        assert other is new and panel.buffer.name == "p"
        tool = api.buffers.create("tool")
        api.in_scope(tool).values.set(cs.REGION, Region.LEFT)
        docked = layout.place(tool, "right", beside=v)
        assert layout.region_of(docked) is Region.LEFT and layout.active is docked


@async_test
async def test_closing_a_buffer_doesnt_show_a_docked_one_in_main():
    async with core() as (api, _):
        layout, main = client(api).layout, client(api).view
        doc, tool = api.buffers.create("t-doc"), api.buffers.create("t-tool")
        main.show(doc)
        docked = layout.open(tool, region=Region.RIGHT)
        api.buffers.close(doc)
        assert main.buffer not in (doc, tool) and docked.buffer is tool
