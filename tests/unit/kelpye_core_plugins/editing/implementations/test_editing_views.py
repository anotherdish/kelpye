"""editing's View and help commands with the View Settings and Command
availability: ``close-other-views`` leaves dedicated Views, M-x offers
only available Commands, and ``describe-command`` says why one is
unavailable.
"""

from __future__ import annotations

from kelpye.interfaces.core_settings import COMMANDS_DISABLED, DEDICATED
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.view import Cells, Container, Direction
from kelpye_core_plugins import EditingPlugin
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client


def setup(api: UserApi) -> None:
    api.enable(EditingPlugin)


@async_test
async def test_close_other_views_leaves_dedicated_views() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        bar = layout.open(api.buffers.create("bar", listed=False), beside=None, side=Direction.UP, size=Cells(1),
                          focus=False)
        api.at(bar).values.set(DEDICATED, True)
        other = layout.split(v, focus=False)
        await api.commands.run("close-other-views", view=v)
        ids = {x.id for x in layout.views()}
        assert ids == {v.id, bar.id} and other.id not in ids


@async_test
async def test_describe_command_shows_why_it_is_unavailable_and_where_that_came_from() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        api.at(v.buffer).values.set(COMMANDS_DISABLED, frozenset({"close-view"}))
        body = await api.commands.run("describe-command", view=v, name="close-view")
        assert isinstance(body, str) and "Unavailable here: disabled, from user at buffer scope" in body
        body = await api.commands.run("describe-command", view=v, name="split-view")
        assert isinstance(body, str) and "Unavailable here" not in body


@async_test
async def test_toggle_zoom_view_zooms_then_unzooms() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        layout.split(v, focus=False)
        await api.commands.run("toggle-zoom-view", view=v)
        assert isinstance(root := layout.root, Container) and root.zoomed and v.zoomed
        await api.commands.run("toggle-zoom-view", view=v)
        assert isinstance(root := layout.root, Container) and not root.zoomed and not v.zoomed


@async_test
async def test_toggle_zoom_view_count_zooms_that_many_levels() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        b = layout.split(v, focus=False)
        c = layout.open(api.buffers.create("c"), beside=b, side=Direction.DOWN, focus=False)
        await api.commands.run("toggle-zoom-view", view=c, count=1)
        root = layout.root
        assert isinstance(root, Container) and isinstance(inner := root.children[1], Container)
        assert inner.zoomed and not root.zoomed
