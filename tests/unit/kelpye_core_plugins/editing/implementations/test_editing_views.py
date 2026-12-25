"""editing's View and help commands with the View Settings and Command
availability: ``view-others-close`` leaves dedicated Views, M-x offers
only available Commands, and ``command-describe`` says why one is
unavailable; ``scroll``, ``page-scroll`` and ``recenter`` count rows.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.core_settings import COMMANDS_DISABLED, DEDICATED, REGION, WRAP
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.decoration import EmbedBlock
from kelpye.interfaces.ui.embed import Image
from kelpye.interfaces.ui.view import Axis, Container, Direction, Flex, Region, Wrap
from kelpye_core_plugins import EditingPlugin
from kelpye_core_plugins.editing.implementations.help import HELP
from kelpye_core_plugins.editing.interfaces import CannotMove, CannotResize
from tests.unit.implementations.core.presentation_helpers import client as client_with_embeds, png
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until


def setup(api: UserApi) -> None:
    api.enable(EditingPlugin)


@async_test
async def test_close_other_views_leaves_dedicated_views() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        bar = layout.open(api.buffers.create("bar", listed=False), beside=None, side=Direction.UP, size=Flex.fixed(1),
                          focus=False)
        api.in_scope(bar).values.set(DEDICATED, True)
        other = layout.split(v, focus=False)
        await api.commands.run("view-others-close", view=v)
        ids = {x.id for x in layout.views()}
        assert ids == {v.id, bar.id} and other.id not in ids


@async_test
async def test_describe_command_shows_why_it_is_unavailable_and_where_that_came_from() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        api.in_scope(v.buffer).values.set(COMMANDS_DISABLED, frozenset({"view-close"}))
        body = await api.commands.run("command-describe", view=v, name="view-close")
        assert isinstance(body, str) and "Unavailable here: disabled, from user at buffer scope" in body
        body = await api.commands.run("command-describe", view=v, name="view-split")
        assert isinstance(body, str) and "Unavailable here" not in body


@async_test
async def test_toggle_zoom_view_zooms_then_unzooms() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        await api.commands.run("view-zoom-toggle", view=v)
        assert isinstance(root := layout.root, Container) and root.zoomed and v.zoomed
        await api.commands.run("view-zoom-toggle", view=v)
        assert isinstance(root := layout.root, Container) and not root.zoomed and not v.zoomed


@async_test
async def test_toggle_zoom_view_count_zooms_that_many_levels() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.DOWN, focus=False)
        await api.commands.run("view-zoom-toggle", view=c, count=1)
        root = layout.root
        assert isinstance(root, Container) and isinstance(inner := root.children[1], Container)
        assert inner.zoomed and not root.zoomed


# --- scrolling by rows -----------------------------------------------------------------------


def wrapping(api: UserApi):  # type: ignore[no-untyped-def]
    """The active View, ``ui.wrap`` char, showing 100 lines of three rows each."""
    v = view(api)
    api.in_scope(v).values.set(WRAP, Wrap.CHAR)
    v.show(api.buffers.create("rows", text="\n".join("x" * (v.width * 3) for _ in range(100))))
    return v


@async_test
async def test_scroll_counts_wrapped_rows_and_keeps_the_cursor_on_its_row_cell() -> None:
    async with core(setup) as (api, _):
        v = wrapping(api)
        v.select(SelectionSet.cursor(Position(0, 5)))
        await api.commands.run("scroll", view=v, rows=4)
        assert (v.top_line, v.top_row) == (1, 1)
        assert v.selections.main.head == Position(1, v.width + 5)  # its first row now, same cell


@async_test
async def test_page_scroll_moves_page_and_cursor_by_rows() -> None:
    async with core(setup) as (api, _):
        v = wrapping(api)
        v.select(SelectionSet.cursor(Position(0, 5)))
        await api.commands.run("page-scroll", view=v, halves=1)
        half = v.height // 2
        assert (v.top_line, v.top_row) == divmod(half, 3)
        assert v.selections.main.head == Position(half // 3, half % 3 * v.width + 5)


@async_test
async def test_recenter_puts_the_cursors_row_at_top_center_or_bottom() -> None:
    async with core(setup) as (api, _):
        v = wrapping(api)
        v.select(SelectionSet.cursor(Position(50, v.width + 1)))  # row 151
        await api.commands.run("recenter", view=v, where="top")
        assert (v.top_line, v.top_row) == (50, 1)
        await api.commands.run("recenter", view=v, where="center")
        assert (v.top_line, v.top_row) == divmod(151 - v.height // 2, 3)
        await api.commands.run("recenter", view=v, where="bottom")
        assert (v.top_line, v.top_row) == divmod(151 - v.height + 1, 3)


@async_test
async def test_scrolling_counts_embed_block_rows() -> None:
    async with client_with_embeds(setup) as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="\n".join(f"l{n}" for n in range(40)))
        v.show(b)
        api.decoration_layer(b, "plots").replace([EmbedBlock(1, api.embed(Image(png(), "image/png", "a dot")).id, 3)], version=b.version)
        await d.refresh()
        await api.commands.run("scroll", view=v, rows=2)
        assert (v.top_line, v.top_row) == (1, 1)
        assert v.selections.main.head == Position(2, 0)  # line 1's text row is scrolled out
        api.decoration_layer(b, "plots").replace([EmbedBlock(25, api.embed(Image(png(), "image/png", "a dot")).id, 3)], version=b.version)
        await d.refresh()
        v.select(SelectionSet.cursor(Position(30, 0)))
        await api.commands.run("recenter", view=v, where="bottom")
        assert (v.top_line, v.top_row) == (30 - (v.height - 1) + 3, 0)  # line 25's block takes 3 rows
        assert v.visible_rows()[-1].start == Position(30, 0)


def grows(api: UserApi) -> list[float]:
    root = client(api).layout.root
    assert isinstance(root, Container)
    return [f.grow for f in root.flex]


@async_test
async def test_resize_view_moves_by_times_count_cells() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        before = v.width, b.width
        await api.commands.run("view-resize", view=v, axis=Axis.WIDTH, by=2, count=3)
        assert (v.width, b.width) == (before[0] + 6, before[1] - 6)
        await api.commands.run("view-resize", view=v, axis=Axis.WIDTH, by=-1)
        assert v.width == before[0] + 5


@async_test
async def test_resize_view_to_a_fraction() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        await api.commands.run("view-resize", view=v, axis=Axis.WIDTH, to=0.25)
        assert grows(api) == pytest.approx([0.25, 0.75])


@async_test
async def test_resize_view_with_no_split_fails_with_cannot_resize() -> None:
    async with core(setup) as (api, _):
        with pytest.raises(CannotResize):
            await api.commands.run("view-resize", view=view(api), axis=Axis.HEIGHT, by=1)


@async_test
async def test_balance_views_evens_the_splits() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        await api.commands.run("view-resize", view=v, axis=Axis.WIDTH, to=0.8)
        await api.commands.run("view-balance", view=v)
        assert grows(api) == pytest.approx([0.5, 0.5])


# --- docks ----------------------------------------------------------------------------------------


@async_test
async def test_dock_toggle_hides_and_shows_a_dock_and_fails_for_none() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("p"), region=Region.RIGHT, focus=False)
        await api.commands.run("dock-toggle", view=v, region="right")
        assert [d.shown for d in layout.docks()] == [False]
        await api.commands.run("dock-toggle", view=v, region="right")
        assert [d.shown for d in layout.docks()] == [True]
        with pytest.raises(CannotMove):
            await api.commands.run("dock-toggle", view=v, region="left")


@async_test
async def test_dock_toggle_without_a_region_hides_the_focused_dock() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("l"), region=Region.LEFT, focus=False)
        panel = layout.open(api.buffers.create("r"), region=Region.RIGHT)
        await api.commands.run("dock-toggle", view=panel)
        assert {d.region: d.shown for d in layout.docks()} == {Region.LEFT: True, Region.RIGHT: False}
        assert layout.active is v and not panel.closed


@async_test
async def test_dock_toggle_without_a_region_asks_which_outside_a_dock() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.open(api.buffers.create("p"), region=Region.LEFT, focus=False)
        run = asyncio.ensure_future(api.commands.run("dock-toggle", view=v))
        await until(lambda: client(api).prompt.active is not None)
        assert layout.docks()[0].shown
        client(api).prompt.accept()  # the first dock offered: left
        await run
        assert not layout.docks()[0].shown


@async_test
async def test_dock_focus_focuses_the_docks_recent_view_showing_it() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.BOTTOM, focus=False)
        layout.set_dock_shown(Region.BOTTOM, False)
        await api.commands.run("dock-focus", view=v, region="bottom")
        assert layout.active is panel and layout.docks()[0].shown
        with pytest.raises(CannotMove):
            await api.commands.run("dock-focus", view=v, region="main")


@async_test
async def test_view_region_move_moves_this_view() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v)
        await api.commands.run("view-region-move", view=w, region="left")
        assert layout.region_of(w) is Region.LEFT


@async_test
async def test_close_other_views_stays_in_this_views_region() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        w = layout.split(v, focus=False)
        a = layout.open(api.buffers.create("a"), region=Region.RIGHT)
        b = layout.open(api.buffers.create("b"), region=Region.RIGHT)
        await api.commands.run("view-others-close", view=a)
        assert b.closed and not w.closed
        await api.commands.run("view-others-close", view=v)
        assert w.closed and not a.closed


@async_test
async def test_buffer_switch_and_next_from_a_dock_show_a_main_buffer_in_main() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.LEFT)
        doc = api.buffers.create("doc")
        await api.commands.run("buffer-switch", view=panel, name="doc")
        assert v.buffer is doc and panel.buffer.name == "p" and layout.active is v
        docked = api.buffers.create("q")
        api.in_scope(docked).values.set(REGION, Region.LEFT)
        await api.commands.run("buffer-switch", view=panel, name="q")
        assert panel.buffer is docked  # a Buffer of the same dock: shown in place
        layout.focus(panel)
        await api.commands.run("buffer-next", view=panel)
        assert panel.buffer is docked and layout.region_of(layout.active) is Region.MAIN


@async_test
async def test_find_file_from_a_dock_opens_in_main(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        (tmp_path / "f.txt").write_text("hi")
        layout, v = client(api).layout, view(api)
        panel = layout.open(api.buffers.create("p"), region=Region.BOTTOM)
        await api.commands.run("file-open", view=panel, path=str(tmp_path / "f.txt"))
        assert v.buffer.name == "f.txt" and panel.buffer.name == "p"


@async_test
async def test_help_asked_from_a_dock_opens_in_main() -> None:
    async with core(setup) as (api, _):
        layout = client(api).layout
        panel = layout.open(api.buffers.create("p"), region=Region.RIGHT)
        await api.commands.run("command-describe", view=panel, name="view-split")
        shown = next(x for x in layout.views() if x.buffer.name == HELP)
        assert layout.region_of(shown) is Region.MAIN


@pytest.mark.parametrize("name", ["undo", "redo", "undo-travel", "line-open", "text-insert"])
@async_test
async def test_an_edit_scrolls_to_the_cursor(name: str) -> None:
    args = {"undo-travel": {"steps": -1}, "line-open": {"above": False}, "text-insert": {"text": "x"}}.get(name, {})
    async with core(setup) as (api, _):
        v = view(api)
        v.show(api.buffers.create("t-long", text="line\n" * 300))
        v.select(SelectionSet.cursor(Position(250, 0)))
        await api.commands.run("text-insert", view=v, text="edit")
        if name == "redo":
            await api.commands.run("undo", view=v)
        v.scroll_to(0)
        await api.commands.run(name, view=v, **args)
        assert v.visible_rows()[0].start <= v.selections.main.head <= v.visible_rows()[-1].end
