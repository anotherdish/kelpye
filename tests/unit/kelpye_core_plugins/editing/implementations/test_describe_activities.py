"""editing's Activity commands: ``key-describe`` naming the Activity a key
is bound at and its live runs, ``activities-show`` and ``activity-stop``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import buffer_save
from tests.unit.interfaces.harness import async_test, core, view

TOUR = Activity("tour", "Tour", "A test walkthrough.")


class TourPlugin(Plugin):
    name: ClassVar[str] = "tour"

    def activate(self, api: PluginApi) -> None:
        api.register_activity(TOUR)

        @command("tour-begin")
        def tour_begin() -> None:
            api.begin(TOUR)

        api.register_command(tour_begin)


def setup(api: UserApi) -> None:
    api.enable(EditingPlugin)
    api.enable(TourPlugin)
    api.in_scope(TOUR).keymap.bind(KeyBind("C-c n", buffer_save))


@async_test
async def test_describe_key_names_the_activity_and_its_live_runs() -> None:
    async with core(setup) as (api, _):
        await api.commands.run("tour-begin")
        body = await api.commands.run("key-describe", view=view(api), keys="C-c n")
        assert isinstance(body, str)
        assert "activity tour" in body and "active: tour#1, started by" in body


@async_test
async def test_describe_activities_lists_runs_with_cause_and_each_activitys_keys() -> None:
    async with core(setup) as (api, _):
        await api.commands.run("tour-begin")
        body = await api.commands.run("activities-show", view=view(api))
        assert isinstance(body, str)
        assert "tour#1" in body and "owner tour:tour-1" in body and "caused by command tour-begin" in body
        assert "tour (Tour), registered by tour: A test walkthrough." in body
        assert "C-c n  buffer-save  (any state, user" in body


@async_test
async def test_end_activity_ends_a_run() -> None:
    async with core(setup) as (api, _):
        await api.commands.run("tour-begin")
        await api.commands.run("activity-stop", view=view(api), run="tour#1")
        assert not api.activities.running()
        body = await api.commands.run("activities-show", view=view(api))
        assert isinstance(body, str) and "Running (newest first):\n  none" in body
