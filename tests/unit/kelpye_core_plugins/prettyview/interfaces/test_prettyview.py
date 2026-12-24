"""The bundled ``prettyview`` Plugin (kelpye_core_plugins/prettyview/interfaces):
named presets of View chrome values, written at GLOBAL by a child Owner
named after the preset; ``prettyview.preset`` and the session-only choice
of ``prettyview-preset-set``.
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.config.settings import ConfigurationRefused, Setting
from kelpye.interfaces.runtime.plugin import Plugin, UserApi
from kelpye_core_plugins.prettyview.interfaces import PLUGIN, PRESET, PRESETS, SETTINGS
from kelpye_core_plugins.prettyview.interfaces.commands import prettyview_preset_set
from tests.unit.interfaces.harness import allow_agents, async_test, core, no_installed_plugins
from tests.unit.interfaces.ui.ui_helpers import client, until

CHROME: frozenset[Setting[Any]] = frozenset({
    cs.VIEW_GAP, cs.VIEW_MARGIN, cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS, cs.VIEW_CHROME,
    cs.FACE_VIEW_BORDER, cs.FACE_VIEW_BORDER_ACTIVE,
})
"""What a preset may set: ui/chrome.py's Settings and faces, less view-border-agent."""


def prettyview() -> type[Plugin]:
    """The Plugin class, ``kelpye_core_plugins.prettyview.PrettyviewPlugin``
    (as ``init.py`` imports it); looked up late so the pure tests below run
    without it."""
    cls = getattr(importlib.import_module("kelpye_core_plugins.prettyview"), "PrettyviewPlugin")
    assert isinstance(cls, type) and issubclass(cls, Plugin)
    return cls


def enabled(preset: str | None = None, before: Any = None, after: Any = None) -> Any:
    """A setup: ``before(api)``, enable prettyview (with ``preset``), ``after(api)``."""

    def setup(api: UserApi) -> None:
        if before is not None:
            before(api)
        if preset is None:
            api.enable(prettyview())
        else:
            api.enable(prettyview(), preset=preset)
        if after is not None:
            after(api)

    return setup


def source(api: UserApi, setting: Setting[Any]) -> str:
    return api.settings.resolve(setting).provenance.source


def assert_defaults(api: UserApi) -> None:
    for s in CHROME:
        r = api.settings.resolve(s)
        assert r.value == s.default and not r.provenance.source.startswith(PLUGIN), s.name


def assert_preset(api: UserApi, name: str) -> None:
    for s in CHROME:
        r = api.settings.resolve(s)
        if s in PRESETS[name]:  # type: ignore[index]
            assert r.value == PRESETS[name][s], s.name  # type: ignore[index]
            assert (r.provenance.source, r.provenance.scope) == (f"{PLUGIN}:{name}", GLOBAL), s.name
        else:
            assert r.value == s.default, s.name


# --- the presets --------------------------------------------------------------------------------


def test_the_presets_are_default_minimal_rounded_and_spacious() -> None:
    assert list(PRESETS) == ["default", "minimal", "rounded", "spacious"]
    assert dict(PRESETS["default"]) == {}


@pytest.mark.parametrize("name", list(PRESETS))
def test_a_preset_sets_only_view_chrome(name: str) -> None:
    assert set(PRESETS[name]) <= CHROME  # type: ignore[index]


@pytest.mark.security
@pytest.mark.parametrize("name", list(PRESETS))
def test_no_preset_sets_view_border_agent(name: str) -> None:
    assert cs.FACE_VIEW_BORDER_AGENT not in PRESETS[name]  # type: ignore[index]


@pytest.mark.parametrize("name", list(PRESETS))
def test_every_preset_value_is_valid(name: str) -> None:
    for setting, value in PRESETS[name].items():  # type: ignore[index]
        if setting.validate is not None:
            assert setting.validate(value) == value, setting.name
        else:
            assert isinstance(value, setting.type), setting.name


@pytest.mark.parametrize("name", list(PRESETS))
def test_the_preset_setting_accepts_every_preset(name: str) -> None:
    assert PRESET.validate is not None and PRESET.validate(name) == name


@pytest.mark.parametrize("bad", ["fancy", "", "Rounded", 1, None])
def test_the_preset_setting_rejects_anything_else(bad: Any) -> None:
    assert PRESET.validate is not None
    with pytest.raises(ValueError):
        PRESET.validate(bad)


def test_the_preset_setting() -> None:
    assert (PRESET.name, PRESET.default, PRESET.read_at) == ("prettyview.preset", "default", "global")
    assert SETTINGS == (PRESET,)
    assert (PLUGIN, prettyview_preset_set.name) == ("prettyview", "prettyview-preset-set")


# --- enabling -----------------------------------------------------------------------------------------


@async_test
async def test_enabling_with_a_preset_writes_its_values_at_global_as_prettyview_preset() -> None:
    async with core(enabled("rounded"), attach=False) as (api, _):
        assert api.settings.get(PRESET) == "rounded"
        assert_preset(api, "rounded")


@async_test
async def test_enabling_without_a_preset_keeps_the_cores_defaults() -> None:
    async with core(enabled(), attach=False) as (api, _):
        assert api.settings.get(PRESET) == "default"
        assert_defaults(api)


@async_test
async def test_the_users_values_win_over_a_presets_whenever_they_were_set() -> None:
    def before(api: UserApi) -> None:
        api.values.set(cs.VIEW_RADIUS, 3)

    def after(api: UserApi) -> None:
        api.values.set(cs.VIEW_GAP, (0, 0))

    async with core(enabled("rounded", before, after), attach=False) as (api, _):
        assert (api.settings.get(cs.VIEW_RADIUS), source(api, cs.VIEW_RADIUS)) == (3, "user")
        assert (api.settings.get(cs.VIEW_GAP), source(api, cs.VIEW_GAP)) == ((0, 0), "user")
        assert source(api, cs.VIEW_BORDER) == f"{PLUGIN}:rounded"


@async_test
async def test_a_users_narrower_scope_wins_over_a_preset() -> None:
    async with core(enabled("rounded")) as (api, _):
        v = client(api).view
        api.in_scope(v).values.set(cs.VIEW_RADIUS, 2)
        assert api.settings.get(cs.VIEW_RADIUS, v) == 2


@async_test
async def test_disabling_leaves_the_cores_defaults() -> None:
    async with core(enabled("spacious"), attach=False) as (api, _):
        api.disable(prettyview())
        assert_defaults(api)


@async_test
async def test_no_keys_are_bound() -> None:
    async with core(enabled("rounded"), attach=False) as (api, _):
        assert [k for k in api.keys.keymaps(GLOBAL) if k.owner.startswith(PLUGIN)] == []
        assert list(api.keys.where_is(prettyview_preset_set, None)) == []


# --- choosing --------------------------------------------------------------------------------------


@async_test
async def test_choosing_replaces_the_previous_presets_values() -> None:
    async with core(enabled("rounded"), attach=False) as (api, _):
        await api.commands.run(prettyview_preset_set.with_args(name="minimal"))
        assert_preset(api, "minimal")
        await api.commands.run(prettyview_preset_set.with_args(name="spacious"))
        assert_preset(api, "spacious")
        await api.commands.run(prettyview_preset_set.with_args(name="default"))
        assert_defaults(api)


@async_test
async def test_a_choice_is_session_state_not_configuration() -> None:
    async with core(enabled("rounded"), attach=False) as (api, _):
        await api.commands.run(prettyview_preset_set.with_args(name="minimal"))
        r = api.settings.resolve(PRESET)
        assert r.value == "rounded" and r.provenance.source == "user"


@async_test
async def test_an_unknown_preset_is_a_value_error_and_changes_nothing() -> None:
    async with core(enabled("rounded"), attach=False) as (api, _):
        with pytest.raises(ValueError):
            await api.commands.run(prettyview_preset_set.with_args(name="fancy"))
        assert_preset(api, "rounded")


@async_test
async def test_choosing_without_a_name_asks_from_the_presets() -> None:
    async with core(enabled("rounded")) as (api, d):
        assert d is not None
        task = asyncio.create_task(api.commands.run(prettyview_preset_set))
        await until(lambda: task.done() or client(api).prompt.active is not None)
        active = client(api).prompt.active
        assert active is not None
        assert {c.label for c in active.candidates} == set(PRESETS)
        client(api).prompt.cancel()
        await asyncio.gather(task, return_exceptions=True)


@async_test
async def test_a_reload_returns_to_the_configured_preset(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)
    async with core(enabled("rounded"), attach=False) as (api, _):
        await api.commands.run(prettyview_preset_set.with_args(name="minimal"))
        await api.commands.run("config-reload")
        assert_preset(api, "rounded")


@pytest.mark.security
@async_test
async def test_an_agent_sessions_choice_is_refused_whatever_its_permissions() -> None:
    def after(api: UserApi) -> None:
        allow_agents(api, prettyview_preset_set)

    async with core(enabled("rounded", after=after), attach=False) as (api, _):
        session = api.child("t-session", label="Agent", agent_session=True)
        with session.acting(), pytest.raises(ConfigurationRefused):
            await api.commands.run(prettyview_preset_set.with_args(name="minimal"))
        assert_preset(api, "rounded")
