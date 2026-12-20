"""Layout (ui/view.py): the Container tree, Floating Views and focus."""

from __future__ import annotations

import asyncio

import pytest

from kelpye.interfaces.core_settings import DEDICATED, FOCUSABLE
from kelpye.interfaces.runtime.events import ViewClosed, ViewCreated, ViewFocused, ZoomChanged
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import (
    AtCenter,
    AtCorner,
    AtPosition,
    Beside,
    Cells,
    Container,
    Corner,
    Direction,
    Leaf,
    Mode,
    Share,
    Side,
    ViewId,
)
from kelpye.interfaces.ui.client import Rect
from tests.unit.interfaces.harness import async_test, core, edit, logged, view
from tests.unit.interfaces.ui.ui_helpers import agent, client, start_prompt

TOP_RIGHT = AtCorner(Corner.TOP_RIGHT)


def ids(views) -> list[ViewId]:
    return [v.id for v in views]


def shape(node):
    """The tree as nested (mode, children) tuples of ViewIds."""
    if isinstance(node, Leaf):
        return node.view
    return (node.mode, tuple(shape(c) for c in node.children))


# --- open -------------------------------------------------------------------------


@async_test
async def test_tree_starts_as_one_leaf():
    async with core() as (api, _):
        layout = client(api).layout
        assert layout.root == Leaf(view(api).id)


@async_test
async def test_open_beside_a_lone_view_wraps_both_in_a_split():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        new = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, new.id))


@async_test
async def test_open_left_goes_before():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        new = layout.open(api.buffers.create("b"), beside=v, side=Direction.LEFT)
        assert shape(layout.root) == (Mode.SPLIT_H, (new.id, v.id))


@async_test
async def test_open_along_the_containers_axis_adds_a_sibling():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.RIGHT)
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, b.id, c.id))


@async_test
async def test_open_across_the_containers_axis_wraps_the_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.DOWN)
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, (Mode.SPLIT_V, (b.id, c.id))))


@async_test
async def test_open_beside_a_view_in_a_tabbed_container_adds_a_tab():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        layout.set_mode(b, Mode.TABBED)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.RIGHT)
        assert shape(layout.root) == (Mode.TABBED, (v.id, b.id, c.id))


@async_test
async def test_open_with_no_beside_docks_at_the_edge_of_the_tree():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.DOWN)
        panel = layout.open(api.buffers.create("panel"), side=Direction.LEFT, size=Cells(20))
        root = layout.root
        assert isinstance(root, Container)
        assert shape(root) == (Mode.SPLIT_H, (panel.id, (Mode.SPLIT_V, (v.id, b.id))))
        assert root.sizes[0] == Cells(20)


@async_test
async def test_open_size_defaults_to_an_equal_share():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("b"), beside=v)
        root = layout.root
        assert isinstance(root, Container)
        assert root.sizes[0] == root.sizes[1]
        assert isinstance(root.sizes[1], Share)


@async_test
async def test_open_focuses_the_new_view_by_default():
    async with core() as (api, _):
        layout = client(api).layout
        new = layout.open(api.buffers.create("b"), beside=view(api))
        assert layout.active.id == new.id


@async_test
async def test_open_without_focus_keeps_the_active_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("b"), beside=v, focus=False)
        assert layout.active.id == v.id


@async_test
async def test_open_beside_a_float_raises():
    async with core() as (api, _):
        layout = client(api).layout
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        with pytest.raises(ValueError):
            layout.open(api.buffers.create("b"), beside=f)


@async_test
async def test_open_publishes_view_created():
    async with core() as (api, _):
        new = client(api).layout.open(api.buffers.create("b"), beside=view(api))
        assert new.id in [r.event.view for r in logged(api, ViewCreated)]


# --- split ------------------------------------------------------------------------


@async_test
async def test_split_shows_the_same_buffer_with_a_copy_of_its_selections():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        edit(v.buffer, Position(0, 0), "hello")
        sel = SelectionSet((Selection(Position(0, 1), Position(0, 3)),))
        v.select(sel)
        new = layout.split(v)
        assert new.buffer.id == v.buffer.id
        assert new.selections == sel
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, new.id))


@async_test
async def test_split_selections_are_independent():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        edit(v.buffer, Position(0, 0), "hello")
        new = layout.split(v)
        new.select(SelectionSet.cursor(Position(0, 4)))
        assert v.selections.main.head != Position(0, 4)


@async_test
async def test_split_without_focus_keeps_the_active_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, Direction.DOWN, focus=False)
        assert layout.active.id == v.id


# --- recent_tree_view -----------------------------------------------------------------


@async_test
async def test_recent_tree_view_is_the_last_active_tree_view_while_a_prompt_is_open():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        bar = layout.open(api.buffers.create("bar"), beside=None, side=Direction.UP, focus=False)
        api.at(bar).values.set(FOCUSABLE, False)
        right = layout.split(v)
        assert layout.recent_tree_view().id == right.id
        layout.focus(v)
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        assert layout.active.prompt
        assert layout.recent_tree_view().id == v.id  # not the prompt, nor the first (the bar)
        client(api).prompt.cancel()
        await asyncio.gather(task, return_exceptions=True)


@async_test
async def test_recent_tree_view_skips_unfocusable_and_floating_views():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        other = layout.split(v)
        layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=5, max_height=5)
        api.at(other).values.set(FOCUSABLE, False)
        assert layout.recent_tree_view().id == v.id


# --- place ------------------------------------------------------------------------


@async_test
async def test_place_other_splits_right_when_there_is_no_other_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        placed = layout.place(b, "other", beside=v)
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, placed.id))
        assert placed.buffer is b and layout.active.id == placed.id


@async_test
async def test_place_other_reuses_the_most_recently_focused_other_undedicated_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        older = layout.open(api.buffers.create("x"), beside=v)
        newer = layout.open(api.buffers.create("y"), beside=v, side=Direction.DOWN)
        api.at(newer).values.set(DEDICATED, True)
        layout.focus(v)
        b = api.buffers.create("b")
        assert layout.place(b, "other", beside=v).id == older.id
        assert older.buffer is b and len(layout.views()) == 3


@async_test
async def test_place_replace_shows_in_beside_unless_it_is_dedicated():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        assert layout.place(b, "replace", beside=v).id == v.id and v.buffer is b
        api.at(v).values.set(DEDICATED, True)
        c = api.buffers.create("c")
        placed = layout.place(c, "replace", beside=v)
        assert placed.id != v.id and placed.buffer is c and v.buffer is b


@async_test
async def test_place_tab_and_sides_open_new_views():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        tab = layout.place(api.buffers.create("t"), "tab", beside=v)
        assert shape(layout.root) == (Mode.TABBED, (v.id, tab.id))
        below = layout.place(api.buffers.create("d"), "below", beside=tab)
        assert layout.active.id == below.id and len(layout.views()) == 3


@async_test
async def test_place_focuses_a_view_already_showing_the_buffer():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = api.buffers.create("b")
        shown = layout.open(b, beside=v)
        layout.focus(v)
        assert layout.place(b, "below", beside=v).id == shown.id
        assert layout.active.id == shown.id and len(layout.views()) == 2


# --- open_tab ---------------------------------------------------------------------


@async_test
async def test_open_tab_wraps_a_view_that_is_the_whole_tree_in_a_tabbed_container():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        new = layout.open_tab(api.buffers.create("b"), beside=v)
        assert shape(layout.root) == (Mode.TABBED, (v.id, new.id))
        assert new.buffer.name == "b"


@async_test
async def test_open_tab_joins_a_tabbed_parent_right_after_beside():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v)
        layout.set_mode(b, Mode.TABBED)
        new = layout.open_tab(api.buffers.create("c"), beside=v)
        assert shape(layout.root) == (Mode.TABBED, (v.id, new.id, b.id))


@async_test
async def test_open_tab_wraps_only_beside_inside_a_split_keeping_its_size_and_siblings():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.RIGHT)
        layout.resize(v, Cells(30))
        before = layout.root
        assert isinstance(before, Container)
        new = layout.open_tab(api.buffers.create("d"), beside=b)
        after = layout.root
        assert isinstance(after, Container)
        assert shape(after) == (Mode.SPLIT_H, (v.id, (Mode.TABBED, (b.id, new.id)), c.id))
        assert after.sizes == before.sizes


@async_test
async def test_closing_the_new_tab_collapses_back():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.open(api.buffers.create("b"), beside=v, side=Direction.RIGHT)
        new = layout.open_tab(api.buffers.create("c"), beside=v)
        layout.close(new)
        assert shape(layout.root) == (Mode.SPLIT_H, (v.id, b.id))


@async_test
async def test_open_tab_focuses_and_shows_the_new_tab_by_default():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        new = layout.open_tab(api.buffers.create("b"), beside=v)
        assert layout.active.id == new.id
        root = layout.root
        assert isinstance(root, Container) and root.children[root.focused] == Leaf(new.id)


@async_test
async def test_open_tab_without_focus_keeps_the_active_view_and_shown_tab():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open_tab(api.buffers.create("b"), beside=v, focus=False)
        assert layout.active.id == v.id
        root = layout.root
        assert isinstance(root, Container) and root.children[root.focused] == Leaf(v.id)


@async_test
async def test_open_tab_publishes_view_created():
    async with core() as (api, _):
        new = client(api).layout.open_tab(api.buffers.create("b"), beside=view(api))
        assert new.id in [r.event.view for r in logged(api, ViewCreated)]


@async_test
async def test_open_tab_beside_a_float_raises():
    async with core() as (api, _):
        layout = client(api).layout
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        with pytest.raises(ValueError):
            layout.open_tab(api.buffers.create("b"), beside=f)


@async_test
async def test_open_tab_beside_a_view_not_in_this_layout_raises():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        gone = layout.split(v)
        layout.close(gone)
        before = shape(layout.root)
        with pytest.raises(ValueError):
            layout.open_tab(api.buffers.create("b"), beside=gone)
        assert shape(layout.root) == before


# --- set_mode / resize ----------------------------------------------------------


@async_test
async def test_set_mode_on_the_whole_tree_wraps_it_in_a_container():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.set_mode(v, Mode.TABBED)
        assert shape(layout.root) == (Mode.TABBED, (v.id,))


@async_test
async def test_set_mode_changes_the_parent_container():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.set_mode(b, Mode.STACKED)
        assert shape(layout.root) == (Mode.STACKED, (v.id, b.id))


@async_test
async def test_resize_sets_the_size_within_the_parent():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.resize(b, Cells(30))
        root = layout.root
        assert isinstance(root, Container)
        assert root.sizes[1] == Cells(30)


@async_test
async def test_resize_of_a_float_raises():
    async with core() as (api, _):
        layout = client(api).layout
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        with pytest.raises(ValueError):
            layout.resize(f, Cells(3))


@pytest.mark.parametrize("mode", [Mode.TABBED, Mode.STACKED])
@async_test
async def test_resize_in_a_tabbed_or_stacked_container_raises(mode):
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.set_mode(b, mode)
        with pytest.raises(ValueError):
            layout.resize(b, Cells(3))


# --- neighbor / move ----------------------------------------------------------------


@async_test
async def test_neighbor_in_a_split():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        assert layout.neighbor(v, Direction.RIGHT).id == b.id
        assert layout.neighbor(b, Direction.LEFT).id == v.id


@async_test
async def test_neighbor_at_the_edge_is_none():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v)
        assert layout.neighbor(v, Direction.LEFT) is None
        assert layout.neighbor(v, Direction.UP) is None


@async_test
async def test_neighbor_steps_through_tabs():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.set_mode(v, Mode.TABBED)
        assert layout.neighbor(v, Direction.RIGHT).id == b.id


@async_test
async def test_neighbor_of_a_float_is_the_last_active_tree_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, focus=True)
        for direction in Direction:
            assert layout.neighbor(f, direction).id == b.id


@async_test
async def test_move_past_a_sibling():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        c = layout.split(b)
        layout.move(v, Direction.RIGHT)
        assert shape(layout.root) == (Mode.SPLIT_H, (b.id, v.id, c.id))


@async_test
async def test_move_out_of_a_container_collapses_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, Direction.RIGHT)
        c = layout.split(b, Direction.DOWN)
        layout.move(c, Direction.LEFT)
        # c leaves the SPLIT_V, which is left with one child and collapses.
        tree = shape(layout.root)
        assert tree[0] == Mode.SPLIT_H
        assert set(tree[1]) == {v.id, b.id, c.id}


@async_test
async def test_move_at_the_edge_of_the_tree_does_nothing():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        before = layout.root
        layout.move(v, Direction.LEFT)
        assert layout.root == before
        assert b.id in ids(layout.views())


# --- views / focus / close ----------------------------------------------------------


@async_test
async def test_views_are_depth_first_including_hidden_tabs_excluding_floats():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        c = layout.split(b, Direction.DOWN)
        layout.set_mode(b, Mode.TABBED)
        layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        assert ids(layout.views()) == [v.id, b.id, c.id]


@async_test
async def test_focus_makes_active_and_publishes_view_focused():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.focus(b)
        assert layout.active.id == b.id
        assert logged(api, ViewFocused)[-1].event.view == b.id


@async_test
async def test_show_buffer_focuses_the_most_recently_focused_view_showing_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        other = layout.open(api.buffers.create("other"), beside=b)
        layout.focus(v)
        layout.focus(other)
        assert layout.show_buffer(v.buffer).id == v.id
        assert layout.active.id == v.id and other.buffer.name == "other"


@async_test
async def test_show_buffer_brings_a_hidden_tab_forward():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        t = layout.open_tab(api.buffers.create("t"), beside=v)
        layout.focus(v)
        assert layout.show_buffer(t.buffer).id == t.id
        root = layout.root
        assert isinstance(root, Container) and root.children[root.focused] == Leaf(t.id)


@async_test
async def test_show_buffer_raises_and_focuses_a_float_showing_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        layout.float(api.buffers.create("g"), TOP_RIGHT, max_width=10, max_height=5)
        layout.focus(v)
        assert layout.show_buffer(f.buffer).id == f.id
        assert layout.active.id == f.id and layout.floats()[-1].id == f.id


@async_test
async def test_show_buffer_shows_an_unshown_buffer_in_the_given_view():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        new = api.buffers.create("new")
        assert layout.show_buffer(new, view=b).id == b.id
        assert b.buffer is new and layout.active.id == b.id
        assert layout.show_buffer(api.buffers.create("newer")).id == b.id  # default: the last focused


@async_test
async def test_show_buffer_command_goes_to_the_buffer_by_name():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        b.show(api.buffers.create("target"))
        await api.commands.run("buffer-show", name="target")
        assert layout.active.id == b.id
        with pytest.raises(ValueError):
            await api.commands.run("buffer-show", name="t-missing")


@async_test
async def test_close_collapses_a_container_left_with_one_child():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.close(b)
        assert layout.root == Leaf(v.id)


@async_test
async def test_close_publishes_view_closed():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.close(b)
        assert b.id in [r.event.view for r in logged(api, ViewClosed)]
        assert api.view(b.id) is None


@async_test
async def test_closing_the_active_view_activates_the_most_recently_active():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        c = layout.split(b)
        layout.focus(v)
        layout.focus(c)
        layout.close(c)
        assert layout.active.id == v.id


@async_test
async def test_closing_the_only_tree_view_raises():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.close(view(api))


@async_test
async def test_closing_the_prompt_view_raises():
    async with core() as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        prompt = client(api).prompt
        with pytest.raises(ValueError):
            client(api).layout.close(prompt.active.view)
        prompt.cancel()
        assert await task is None


@async_test
async def test_closing_a_view_keeps_its_buffer_open():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        buf = api.buffers.create("b")
        b = layout.open(buf, beside=v)
        layout.close(b)
        assert api.buffers.get(buf.id) is not None


@async_test
async def test_tree_views_close_with_their_owner():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        owner = api.child("panel")
        with owner.acting():
            p = layout.open(api.buffers.create("p"), beside=v, focus=False)
        owner.close()
        assert ids(layout.views()) == [v.id]
        assert api.view(p.id) is None


# --- floats -------------------------------------------------------------------------


@async_test
async def test_float_does_not_take_focus_by_default():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5)
        assert layout.active.id == v.id
        assert ids(layout.floats()) == [f.id]
        assert f.id not in ids(layout.views())


@async_test
async def test_float_with_focus_becomes_active():
    async with core() as (api, _):
        layout = client(api).layout
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=10, max_height=5, focus=True)
        assert layout.active.id == f.id


@pytest.mark.parametrize(("w", "h"), [(0, 5), (5, 0)])
@async_test
async def test_float_maximum_below_one_raises(w, h):
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=w, max_height=h)


@pytest.mark.parametrize(
    "anchor",
    [AtCorner(Corner.TOP_LEFT, ViewId("nope")), AtCenter(ViewId("nope"))],
)
@async_test
async def test_float_anchor_outside_this_layout_raises(anchor):
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.float(api.buffers.create("f"), anchor, max_width=5, max_height=5)


@async_test
async def test_floats_are_listed_bottom_most_first():
    async with core() as (api, _):
        layout = client(api).layout
        f1 = layout.float(api.buffers.create("f1"), TOP_RIGHT, max_width=5, max_height=5)
        f2 = layout.float(api.buffers.create("f2"), TOP_RIGHT, max_width=5, max_height=5)
        assert ids(layout.floats()) == [f1.id, f2.id]


@async_test
async def test_floating_a_floated_buffer_again_moves_its_float():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        buf = api.buffers.create("f")
        f = layout.float(buf, TOP_RIGHT, max_width=5, max_height=5)
        other = layout.float(api.buffers.create("g"), TOP_RIGHT)
        again = layout.float(buf, AtCorner(Corner.TOP_LEFT, v.id), width=8, face="other")
        assert again is f
        assert ids(layout.floats()) == [f.id, other.id]  # it keeps its place in the drawing order


@async_test
async def test_floating_a_closed_buffer_raises():
    async with core() as (api, _):
        buf = api.buffers.create("f")
        api.buffers.close(buf)
        with pytest.raises(ValueError):
            client(api).layout.float(buf, TOP_RIGHT)


@async_test
async def test_closing_its_buffer_dismisses_a_float_and_can_be_repeated():
    async with core() as (api, _):
        layout = client(api).layout
        buf = api.buffers.create("f")
        layout.float(buf, TOP_RIGHT)
        api.buffers.close(buf)
        api.buffers.close(buf)
        assert list(layout.floats()) == []


@async_test
async def test_float_closes_when_its_anchor_view_closes():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v)
        layout.float(api.buffers.create("f"), AtCorner(Corner.TOP_LEFT, b.id), max_width=5, max_height=5)
        layout.close(b)
        assert list(layout.floats()) == []


@async_test
async def test_float_closes_with_its_owner():
    async with core() as (api, _):
        layout = client(api).layout
        owner = api.child("popup")
        with owner.acting():
            layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=5, max_height=5)
        owner.close()
        assert list(layout.floats()) == []


@async_test
async def test_float_is_drawn_in_the_frame():
    async with core() as (api, d):
        buf = api.buffers.create("f", text="popup")
        f = client(api).layout.float(buf, TOP_RIGHT, max_width=10, max_height=5)
        await d.press("C-c z")  # any input, to wait for a Frame
        assert d.frame is not None and f.id in [vf.view for vf in d.frame.floats]
        assert d.lines(f.id)[0] == "popup"


# --- float sizes and AtCenter --------------------------------------------------------

SCREEN = Rect(0, 0, 80, 23)  # HELLO's 80x24, less the Echo Area


async def float_area(api, d, f) -> Rect:
    await d.press("C-c z")  # any input, to wait for a Frame
    assert d.frame is not None
    return next(vf.area for vf in d.frame.floats if vf.view == f.id)


@async_test
async def test_float_at_center_of_the_screen_with_fixed_cells():
    async with core() as (api, d):
        f = client(api).layout.float(api.buffers.create("f", text="x"), AtCenter(), width=20, height=5)
        assert await float_area(api, d, f) == Rect(9, 30, 20, 5)


@async_test
async def test_float_fractions_of_the_screen():
    async with core() as (api, d):
        f = client(api).layout.float(api.buffers.create("f", text="x"), AtCenter(), width=0.5, height=1.0)
        assert await float_area(api, d, f) == Rect(0, 20, 40, 23)


@async_test
async def test_float_fractions_of_an_anchored_float():
    async with core() as (api, d):
        layout = client(api).layout
        results = layout.float(api.buffers.create("r", text="x"), AtCenter(), width=40, height=10)
        preview = layout.float(api.buffers.create("p", text="x"), AtCorner(Corner.TOP_RIGHT, results.id),
                               width=0.5, height=1.0)
        r = await float_area(api, d, results)
        assert await float_area(api, d, preview) == Rect(r.top, r.left + 20, 20, 10)


@async_test
async def test_a_fixed_axis_ignores_content_while_the_other_fits_it():
    async with core() as (api, d):
        f = client(api).layout.float(api.buffers.create("f", text="abc\ndef"), AtCorner(Corner.TOP_LEFT),
                                     width=30)
        assert await float_area(api, d, f) == Rect(0, 0, 30, 2)


@async_test
async def test_fixed_size_is_clamped_to_the_screen():
    async with core() as (api, d):
        f = client(api).layout.float(api.buffers.create("f", text="x"), AtCenter(), width=500, height=500)
        assert await float_area(api, d, f) == SCREEN


@async_test
async def test_float_without_maximum_fits_content_up_to_the_screen():
    async with core() as (api, d):
        f = client(api).layout.float(api.buffers.create("f", text="hello"), AtCorner(Corner.BOTTOM_RIGHT))
        assert await float_area(api, d, f) == Rect(22, 75, 5, 1)


@async_test
async def test_floating_again_replaces_the_sizes():
    async with core() as (api, d):
        layout = client(api).layout
        buf = api.buffers.create("f", text="hello")
        layout.float(buf, AtCorner(Corner.TOP_LEFT), width=30, height=4)
        f = layout.float(buf, AtCorner(Corner.TOP_LEFT), max_width=80)
        assert await float_area(api, d, f) == Rect(0, 0, 5, 1)


@async_test
async def test_a_float_is_hidden_while_its_anchor_view_is_behind_a_tab():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.set_mode(v, Mode.TABBED)
        f = layout.float(api.buffers.create("f", text="x"), AtCorner(Corner.TOP_LEFT, b.id))
        await d.press("C-c z")  # any input, to wait for a Frame
        assert d.frame is not None and f.id not in [vf.view for vf in d.frame.floats]
        layout.focus(b)
        assert await float_area(api, d, f) is not None


@pytest.mark.parametrize(
    "kw",
    [{"width": 0}, {"height": -1}, {"width": 0.0}, {"width": 1.5}, {"width": True},
     {"width": 5, "max_width": 5}, {"height": 0.5, "max_height": 3}],
)
@async_test
async def test_float_rejects_bad_sizes(kw):
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.float(api.buffers.create("f"), AtCenter(), **kw)


@async_test
async def test_at_center_of_a_view_outside_this_layout_raises():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.float(api.buffers.create("f"), AtCenter(ViewId("nope")), width=5, height=5)


# --- Owner Labels -----------------------------------------------------------------


@async_test
async def test_labelled_actor_opens_views_without_focus():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        with agent(api).acting():
            layout.open(api.buffers.create("b"), focus=False)
            layout.split(v, focus=False)
            layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=5, max_height=5)
        assert layout.active.id == v.id


@async_test
async def test_labelled_actors_views_close_with_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        a = agent(api)
        with a.acting():
            layout.open(api.buffers.create("b"), focus=False)
            layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=5, max_height=5)
        a.close()
        assert ids(layout.views()) == [v.id]
        assert list(layout.floats()) == []


# --- zoom ---------------------------------------------------------------------------


def nested(api):
    """``SPLIT_H [v, SPLIT_V [b, c]]``; returns (layout, v, b, c)."""
    layout, v = client(api).layout, view(api)
    b = layout.split(v)
    c = layout.open(api.buffers.create("c"), beside=b, side=Direction.DOWN)
    return layout, v, b, c


def zooms(api) -> list[bool]:
    return [r.event.zoomed for r in logged(api, ZoomChanged)]


async def area(d, v) -> Rect | None:
    await d.press("C-c z")  # any input, to wait for a Frame
    vf = d.view_frame(v.id)
    return vf.area if vf is not None else None


@async_test
async def test_zoom_sets_its_nearest_containers_and_focuses_the_view():
    async with core() as (api, _):
        layout, v, b, c = nested(api)
        layout.focus(v)
        layout.zoom(c, 1)
        root = layout.root
        assert isinstance(root, Container) and isinstance(inner := root.children[1], Container)
        assert inner.zoomed and not root.zoomed and layout.active is c
        layout.unzoom(c)
        layout.zoom(c)
        root = layout.root
        assert isinstance(root, Container) and isinstance(inner := root.children[1], Container)
        assert root.zoomed and inner.zoomed


@async_test
async def test_zoom_on_the_whole_tree_does_nothing():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.zoom(v)
        assert layout.root == Leaf(v.id) and zooms(api) == [] and not layout.unzoom(v)


@async_test
async def test_zoom_raises_for_a_float_an_unfocusable_view_and_levels_below_one():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        f = layout.float(api.buffers.create("f"), TOP_RIGHT, max_width=5, max_height=5)
        with pytest.raises(ValueError):
            layout.zoom(f)
        with pytest.raises(ValueError):
            layout.zoom(v, 0)
        api.at(b).values.set(FOCUSABLE, False)
        with pytest.raises(ValueError):
            layout.zoom(b)
        assert zooms(api) == []


@async_test
async def test_unzoom_clears_and_says_whether_anything_was_zoomed():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        layout.zoom(v)
        assert layout.unzoom(v)
        root = layout.root
        assert isinstance(root, Container) and not root.zoomed
        assert not layout.unzoom(v)
        assert zooms(api) == [True, False]


@async_test
async def test_zoom_changed_only_when_a_flag_changes():
    async with core() as (api, _):
        layout, v, b, c = nested(api)
        layout.zoom(c)
        layout.zoom(c)
        layout.zoom(c, 1)
        assert zooms(api) == [True]
        assert logged(api, ZoomChanged)[0].event.view == c.id


@async_test
async def test_a_zoomed_split_lays_out_only_the_view():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.zoom(v)
        assert await area(d, v) == SCREEN
        assert await area(d, b) is None


@async_test
async def test_a_zoomed_split_keeps_dedicated_views():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        bar = layout.open(api.buffers.create("bar", listed=False), beside=None, side=Direction.UP, size=Cells(1),
                          focus=False)
        api.at(bar).values.set(DEDICATED, True)
        other = layout.split(v, focus=False)
        layout.zoom(v)
        bar_area, v_area = await area(d, bar), await area(d, v)
        assert bar_area is not None and bar_area.top == 0 and bar_area.height == 1
        assert v_area is not None and v_area.width == SCREEN.width and v_area.top + v_area.height == SCREEN.height
        assert await area(d, other) is None


@async_test
async def test_zoom_one_level_hides_only_the_inner_siblings():
    async with core() as (api, d):
        layout, v, b, c = nested(api)
        layout.zoom(c, 1)
        assert await area(d, b) is None
        assert await area(d, v) is not None


@async_test
async def test_a_zoomed_view_sized_in_cells_still_fills():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        layout.resize(v, Cells(10))
        layout.zoom(v)
        assert await area(d, v) == SCREEN


@async_test
async def test_a_zoomed_tabbed_container_has_no_tab_row():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        t = layout.open_tab(api.buffers.create("t"), beside=v)
        assert (await area(d, t) or SCREEN).top == 1
        layout.zoom(t)
        assert await area(d, t) == SCREEN


@async_test
async def test_a_float_anchored_to_a_hidden_view_isnt_drawn():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        f = layout.float(api.buffers.create("f", text="x"), AtCorner(Corner.TOP_LEFT, b.id))
        layout.zoom(v)
        await d.press("C-c z")
        assert d.frame is not None and f.id not in [vf.view for vf in d.frame.floats]


@async_test
async def test_focusing_a_hidden_view_clears_only_the_containers_hiding_it():
    async with core() as (api, _):
        layout, v, b, c = nested(api)
        layout.zoom(c)
        layout.focus(b)
        root = layout.root
        assert isinstance(root, Container) and isinstance(inner := root.children[1], Container)
        assert root.zoomed and not inner.zoomed
        assert zooms(api) == [True, False]


@async_test
async def test_focusing_the_hidden_neighbor_reveals_it():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.zoom(v)
        other = layout.neighbor(v, Direction.RIGHT)
        assert other is b
        layout.focus(other)
        assert await area(d, v) is not None and await area(d, b) is not None


@async_test
async def test_opening_into_a_zoomed_split_clears_it():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        layout.zoom(v)
        layout.open(api.buffers.create("n"), beside=v, focus=False)
        root = layout.root
        assert isinstance(root, Container) and not root.zoomed and layout.active is v


@async_test
async def test_move_and_resize_keep_zoom():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.split(b, focus=False)
        layout.zoom(b)
        layout.move(b, Direction.RIGHT)
        layout.resize(b, Cells(5))
        root = layout.root
        assert isinstance(root, Container) and root.zoomed and root.children[root.focused] == Leaf(b.id)
        assert zooms(api) == [True]


@async_test
async def test_closing_the_zoomed_view_clears_the_containers_showing_it():
    async with core() as (api, _):
        layout, v, b, c = nested(api)
        layout.zoom(c)
        layout.close(c)
        root = layout.root
        assert isinstance(root, Container) and not root.zoomed
        assert zooms(api) == [True, False]


@async_test
async def test_closing_a_hidden_sibling_collapses_and_clears():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        layout.zoom(v)
        layout.close(b)
        assert layout.root == Leaf(v.id)
        assert zooms(api) == [True, False]


@async_test
async def test_view_zoomed_and_the_default_mode_line():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        f = layout.float(api.buffers.create("f", text="x"), TOP_RIGHT)

        async def mode_line() -> str:
            await d.press("C-c z")
            vf = d.view_frame(v.id)
            assert vf is not None and vf.mode_line is not None
            return "".join(r.text for r in vf.mode_line)

        assert not v.zoomed and "[Z]" not in await mode_line()
        layout.zoom(v)
        assert v.zoomed and not f.zoomed and "[Z]" in await mode_line()
        layout.unzoom(v)
        assert not v.zoomed and "[Z]" not in await mode_line()


# --- AtPosition ------------------------------------------------------------------------


async def cell(d, v, pos: Position) -> tuple[int, int]:
    """The window Cell of ``pos`` in ``v`` (no tabs or wide characters)."""
    await d.press("C-c z")  # any input, to wait for a Frame
    vf = d.view_frame(v.id)
    assert vf is not None
    return vf.text.top + pos.line - v.top_line, vf.text.left + vf.gutter_width + pos.col


def lines(n: int) -> str:
    return "".join(f"line {i}\n" for i in range(n))


@async_test
async def test_at_position_below_flips_above():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        v.show(api.buffers.create("t", text=lines(100)))
        near_top, near_bottom = Position(1, 2), Position(v.top_line + 20, 2)
        f = layout.float(api.buffers.create("f", text="x"), AtPosition(v.id, near_top), width=10, height=3)
        row, col = await cell(d, v, near_top)
        assert await float_area(api, d, f) == Rect(row + 1, col, 10, 3)
        layout.float(f.buffer, AtPosition(v.id, near_top, Side.ABOVE), width=10, height=3)
        assert await float_area(api, d, f) == Rect(row + 1, col, 10, 3)  # no room above
        layout.float(f.buffer, AtPosition(v.id, near_bottom), width=10, height=3)
        row, col = await cell(d, v, near_bottom)
        assert await float_area(api, d, f) == Rect(row - 3, col, 10, 3)  # no room below


@async_test
async def test_at_position_follows_edits():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        buf = api.buffers.create("t", text=lines(10))
        v.show(buf)
        f = layout.float(api.buffers.create("f", text="x"), AtPosition(v.id, Position(3, 4)), width=5, height=1)
        edit(buf, Position(0, 0), "new\nlines\n")
        edit(buf, Position(5, 0), "ab")
        row, col = await cell(d, v, Position(5, 6))
        assert await float_area(api, d, f) == Rect(row + 1, col, 5, 1)


@async_test
async def test_at_position_hidden_when_scrolled_out():
    async with core() as (api, d):
        layout, v = client(api).layout, view(api)
        v.show(api.buffers.create("t", text=lines(200)))
        f = layout.float(api.buffers.create("f", text="x"), AtPosition(v.id, Position(1, 0)), width=5, height=1)
        v.scroll_to(150)
        await d.press("C-c z")  # any input, to wait for a Frame
        assert d.frame is not None and f.id not in [vf.view for vf in d.frame.floats]
        v.scroll_to(0)
        assert await float_area(api, d, f) is not None


@async_test
async def test_at_position_closes_on_view_close_or_switch():
    async with core() as (api, _):
        layout, v = client(api).layout, view(api)
        v.show(api.buffers.create("t", text=lines(5)))
        b = layout.split(v)
        b.show(v.buffer)
        layout.float(api.buffers.create("f"), AtPosition(b.id, Position(1, 0)), width=5, height=1)
        layout.close(b)
        assert list(layout.floats()) == []
        layout.float(api.buffers.create("g"), AtPosition(v.id, Position(1, 0)), width=5, height=1)
        v.show(api.buffers.create("other"))
        assert list(layout.floats()) == []


# --- Beside ----------------------------------------------------------------------------


@async_test
async def test_beside_anchor_flips_left():
    async with core() as (api, d):
        layout = client(api).layout
        menu = layout.float(api.buffers.create("m", text="x"), AtCorner(Corner.TOP_LEFT), width=20, height=5)
        docs = layout.float(api.buffers.create("d", text="x"), Beside(menu.id, 2), width=30, height=4)
        m = await float_area(api, d, menu)
        assert await float_area(api, d, docs) == Rect(m.top + 2, m.left + m.width, 30, 4)
        layout.float(menu.buffer, AtCorner(Corner.TOP_RIGHT), width=20, height=5)
        m = await float_area(api, d, menu)
        assert await float_area(api, d, docs) == Rect(m.top + 2, m.left - 30, 30, 4)  # no room right
        layout.close(menu)
        assert list(layout.floats()) == []
        with pytest.raises(ValueError):
            layout.float(api.buffers.create("e"), Beside(ViewId("nope")), width=5, height=1)


@async_test
async def test_at_position_unknown_view_raises():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            client(api).layout.float(api.buffers.create("f"), AtPosition(ViewId("nope"), Position(0, 0)),
                                     width=5, height=1)
