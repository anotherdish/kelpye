"""Interface contract for Activities (runtime/activity.py): registering and
beginning runs, the Activity Scope in every View's path, what runs own,
``@command(during=...)``, the Activity Events and the mode line.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

import pytest

from kelpye.interfaces.config.scope import GLOBAL, Scope
from kelpye.interfaces.config.settings import ConfigurationRefused, Setting
from kelpye.interfaces.runtime.activity import Activity, ActivityRun, EndReason
from kelpye.interfaces.runtime.command import UnavailableRule, command
from kelpye.interfaces.runtime.events import ActivityEnded, ActivityStarted, CommandInvoked
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.prompt import PromptCancelled
from kelpye.interfaces.ui.view_type import ViewType
from tests.unit.interfaces.harness import NORMAL, async_test, cmd, core, editing, logged, register, view, within
from tests.unit.interfaces.runtime.trace_harness import named
from tests.unit.interfaces.ui.ui_helpers import client, until

WALK = Activity("walk", "Walk", "A test walkthrough.")
OTHER = Activity("other", "Other")
SIZE: Setting[int] = Setting("t.size", int, 1, "A test Setting.", read_at="view")


class Steps(ABC):
    @abstractmethod
    def name(self) -> str: ...


class NamedSteps(Steps):
    def __init__(self, name: str) -> None:
        self._name = name

    def name(self) -> str:
        return self._name


class Walker:
    """A stand-in Plugin that registers ``WALK`` and ``OTHER`` and keeps its api."""

    def __init__(self, name: str = "walker", activities: tuple[Activity, ...] = (WALK, OTHER)) -> None:
        self.api: PluginApi | None = None
        self.runs: list[ActivityRun] = []

        def activate(api: PluginApi) -> None:
            self.api = api
            for a in activities:
                api.register_activity(a)

            if not activities:
                return

            @command("t-walk-begin")
            def begin() -> None:
                self.runs.append(api.begin(WALK))

            api.register_command(begin)

        class P(Plugin):
            def activate(self, api: PluginApi) -> None:
                activate(api)

        P.name = name  # type: ignore[misc]
        self.cls: type[Plugin] = P

    @property
    def papi(self) -> PluginApi:
        assert self.api is not None
        return self.api

    def setup(self, then: Callable[[UserApi], None] = lambda api: None) -> Callable[[UserApi], None]:
        def setup(api: UserApi) -> None:
            editing(api)
            then(api)
            api.enable(self.cls)

        return setup


def activity_scopes(path: Any) -> list[str]:
    return [r.key for r in path if isinstance(r, Activity)]


def runs_cmd(api: UserApi, keys: str, at: Any, type: ViewType | None = None) -> str | None:
    r = api.keys.resolve(parse_keys(keys), within(api, at, *([type] if type else [])))
    return r.command if isinstance(r, Bound) else None


def mode_line(api: UserApi, driver: Any) -> str:
    vf = driver.view_frame(view(api).id)
    assert vf is not None and vf.mode_line is not None
    return "".join(r.text for r in vf.mode_line)


# --- the value ----------------------------------------------------------------------


def test_an_activity_is_its_name_and_names_its_scope() -> None:
    assert Activity("walk", "Another label") == WALK
    assert hash(Activity("walk", "x")) == hash(WALK)
    assert isinstance(WALK, Scope)


@pytest.mark.parametrize("name, label", [("Walk", "W"), ("a b", "W"), ("-a", "W"), ("a" * 33, "W"),
                                         ("walk", ""), ("walk", "x" * 33), ("walk", "a\nb")])
def test_bad_names_and_labels_are_refused(name: str, label: str) -> None:
    with pytest.raises(ValueError):
        Activity(name, label)


# --- registering and beginning ------------------------------------------------------------


@async_test
async def test_only_the_registering_plugin_begins_its_activity() -> None:
    w = Walker()
    other = Walker("rival", activities=())
    async with core(w.setup(lambda api: api.enable(other.cls)), attach=False) as (api, _):
        prov = w.papi.activities.provenance(WALK)
        assert prov is not None and prov.source == "walker"
        assert list(w.papi.activities.registered()) == [WALK, OTHER]
        with pytest.raises(PermissionError):
            other.papi.begin(WALK)
        with pytest.raises(PermissionError):
            api.begin(WALK)
        with pytest.raises(ValueError):
            w.papi.begin(Activity("unknown", "U"))
        with pytest.raises(ValueError):
            other.papi.register_activity(WALK)
        assert not api.activities.running()


@async_test
async def test_a_run_is_a_child_owner_at_the_activity_scope_with_info() -> None:
    w = Walker()
    async with core(w.setup(), attach=False) as (api, _):
        first, second = w.papi.begin(WALK), w.papi.begin(WALK)
        assert first.scopes == (WALK,)
        assert first.info.id == "walk#1" and second.info.id == "walk#2"
        assert first.info.actor == "user" and first.info.owner == first.owner
        assert first.owner.startswith("walker:")
        assert [r.id for r in api.activities.running()] == ["walk#2", "walk#1"]
        assert [r.id for r in api.activities.running(OTHER)] == []
        api.activities.end("walk#2")
        assert [r.id for r in api.activities.running()] == ["walk#1"]
        with pytest.raises(KeyError):
            api.activities.end("walk#2")


# --- the Scope path -----------------------------------------------------------------------


@async_test
async def test_a_views_path_holds_running_activities_newest_first_before_global() -> None:
    w = Walker()
    async with core(w.setup()) as (api, _):
        v = view(api)
        assert activity_scopes(v.scope_path) == []
        walk = w.papi.begin(WALK)
        assert v.scope_path[-2:] == (WALK, GLOBAL)
        assert isinstance(v.scope_path[-3], BufferType)
        other = w.papi.begin(OTHER)
        again = w.papi.begin(WALK)
        assert activity_scopes(v.scope_path) == ["walk", "other"]  # one Scope per Activity, its newest run's place
        again.close()
        assert activity_scopes(v.scope_path) == ["other", "walk"]
        assert activity_scopes(v.buffer.scope_path) == []
        other.close()
        walk.close()
        assert activity_scopes(v.scope_path) == []


@async_test
async def test_activity_keys_beat_global_keys_lose_to_buffer_type_keys_and_wait_for_a_run() -> None:
    w = Walker()

    def bind(api: UserApi) -> None:
        t_global = register(api, lambda: None, "t-global")
        t_walk = register(api, lambda: None, "t-walk")
        api.in_scope(NORMAL).keymap.bind(KeyBind("x", t_global))
        api.in_scope(WALK).keymap.bind(KeyBind("x", t_walk))  # before WALK is registered: it waits
        api.in_scope(PROMPT).keymap.set_default(cmd("t-insert"))

    async with core(w.setup(bind)) as (api, driver):
        assert driver is not None
        v = view(api)
        assert runs_cmd(api, "x", v, NORMAL) == "t-global"
        run = w.papi.begin(WALK)
        assert runs_cmd(api, "x", v, NORMAL) == "t-walk"
        other = client(api).layout.open(api.buffers.create("*other*"))
        assert runs_cmd(api, "x", other, NORMAL) == "t-walk"
        prompt = client(api).prompt
        asking = asyncio.create_task(prompt.read_text("Say: "))
        await until(lambda: prompt.active is not None)
        await driver.press("x")
        active = prompt.active
        assert active is not None and str(active.view.buffer.text) == "x"
        await driver.press("C-g")
        with pytest.raises(PromptCancelled):
            await asking
        run.close()
        assert runs_cmd(api, "x", v, NORMAL) == "t-global"


@async_test
async def test_closing_a_run_removes_what_it_owns_and_an_older_runs_service_is_back() -> None:
    w = Walker()
    async with core(w.setup()) as (api, _):
        v = view(api)
        older = w.papi.begin(WALK)
        older.provide(Steps, NamedSteps("older"))
        newer = w.papi.begin(WALK)
        newer.provide(Steps, NamedSteps("newer"))
        with newer.acting():
            made = api.buffers.create("*walk*")
        assert api.service(Steps, at=v).name() == "newer"
        assert api.service(Steps, at=WALK).name() == "newer"
        newer.close()
        assert api.buffers.get(made.id) is None
        assert api.service(Steps, at=v).name() == "older"
        older.close()
        with pytest.raises(ServiceUnavailable):
            api.service(Steps, at=v)


@async_test
async def test_settings_are_not_set_at_an_activity() -> None:
    w = Walker()
    async with core(w.setup(lambda api: api.declare_setting(SIZE)), attach=False) as (api, _):
        with pytest.raises(ValueError, match="Activity"):
            api.in_scope(WALK).values.set(SIZE, 2)


@async_test
async def test_an_agent_session_cannot_bind_keys_at_an_activity() -> None:
    w = Walker()
    async with core(w.setup(), attach=False) as (api, _):
        session = api.child("session", label="Agent", agent_session=True)
        with session.acting(), pytest.raises(ConfigurationRefused):
            session.in_scope(WALK).keymap.bind(KeyBind("x", cmd("t-insert")))


# --- commands for an Activity ------------------------------------------------------------


@async_test
async def test_a_command_during_an_activity_is_unavailable_until_a_run_is_live() -> None:
    w = Walker()

    def setup(api: UserApi) -> None:
        @command("t-step", during=WALK)
        def step() -> None:
            pass

        api.register_command(step)
        api.in_scope(NORMAL).keymap.bind(KeyBind("s", step))

    async with core(w.setup(setup)) as (api, _):
        v = view(api)
        spec = api.commands.get("t-step")
        assert spec is not None and spec.during == (WALK,)
        why = api.commands.unavailable("t-step", v)
        assert why is not None and why.rule is UnavailableRule.INACTIVE and why.provenance == spec.provenance
        assert all(c.bound is None or c.bound.command != "t-step" for c in api.keys.describe((), within(api, v, NORMAL)))
        run = w.papi.begin(WALK)
        assert api.commands.unavailable("t-step", v) is None
        assert api.commands.unavailable("t-step") is None  # with no View too
        assert any(c.bound is not None and c.bound.command == "t-step" for c in api.keys.describe((), within(api, v, NORMAL)))
        run.close()
        assert api.commands.unavailable("t-step") is not None


def test_during_takes_only_activities() -> None:
    with pytest.raises(TypeError):
        command("t-bad", during="walk")  # type: ignore[arg-type]


# --- Events, spans and the mode line ---------------------------------------------------


@async_test
async def test_started_and_ended_are_published_with_cause_source_and_reason() -> None:
    w = Walker()
    async with core(w.setup(lambda api: api.keymap.bind(KeyBind("C-c w", cmd("t-walk-begin"))))) as (api, driver):
        assert driver is not None
        api.profile.start()
        await driver.press("C-c w")
        run = w.runs[-1]
        started = logged(api, ActivityStarted)[-1]
        invoked = next(r for r in reversed(logged(api, CommandInvoked)) if r.event.command == "t-walk-begin")
        assert started.event.activity == WALK and started.event.run == run.info.id
        assert started.cause == invoked.id and started.source == "user"
        assert run.info.started == started.id
        run.close()
        run.close()
        ended = logged(api, ActivityEnded)
        assert [(e.event.run, e.event.reason) for e in ended] == [(run.info.id, EndReason.CLOSED)]
        assert any(dict(r.attrs).get("activity") == "walk" for r in named(api, "activity.begin"))
        assert any(dict(r.attrs).get("activity") == "walk" for r in named(api, "activity.end"))


@async_test
async def test_a_run_ends_as_owner_gone_when_its_plugin_goes() -> None:
    w = Walker()
    async with core(w.setup(), attach=False) as (api, _):
        run = w.papi.begin(WALK)
        run.provide(Steps, NamedSteps("x"))
        api.disable(w.cls)
        assert [e.event.reason for e in logged(api, ActivityEnded)] == [EndReason.OWNER_GONE]
        assert not api.activities.running()
        with pytest.raises(ServiceUnavailable):
            api.service(Steps, at=WALK)


@async_test
async def test_a_reload_ends_runs_as_owner_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.metadata

    real = importlib.metadata.entry_points

    def entry_points(**kw: Any) -> Any:
        return importlib.metadata.EntryPoints([]) if kw.get("group") == "kelpye.plugins" else real(**kw)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)
    w = Walker()
    async with core(w.setup(), attach=False) as (api, _):
        w.papi.begin(WALK)
        await api.commands.run("config-reload")
        assert [e.event.reason for e in logged(api, ActivityEnded)] == [EndReason.OWNER_GONE]
        assert not api.activities.running()


@async_test
async def test_the_mode_line_shows_each_running_activity_with_its_starters_label() -> None:
    w = Walker()
    async with core(w.setup()) as (api, driver):
        assert driver is not None
        await driver.press("C-g")
        assert "[Walk]" not in mode_line(api, driver)
        bot = w.papi.child("bot", label="Bot")
        with bot.acting():
            run = w.papi.begin(WALK)
        assert run.info.actor == bot.owner and run.info.actor_label == "Bot"
        await driver.press("C-g")
        line = mode_line(api, driver)
        assert "Bot" in line and "[Walk]" in line
        run.close()
        await driver.press("C-g")
        assert "[Walk]" not in mode_line(api, driver)
