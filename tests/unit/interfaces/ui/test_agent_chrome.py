"""The agent exception to ``ConfigurationRefused`` and ``view-chrome-set``
(ui/chrome.py): an Agent Session sets ``AGENT_SETTINGS`` only at the
Scope of a View it is a sub-owner of; its values are its own, go when it
ends, and rank below the user's.

Sessions here are children marked ``agent_session=True``, as the core
marks each Agent Session (``Registrar.child``), acting through
``ChildRegistrar.acting``.
"""

from __future__ import annotations

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.commands import view_chrome_set
from kelpye.interfaces.config.scope import ScopeKind, ScopeRef
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.chrome import AGENT_SETTINGS
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import starter
from tests.unit.interfaces.harness import allow_agents, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until


def setup(api: UserApi) -> None:
    allow_agents(api, view_chrome_set)


def session(api: UserApi, name: str = "t-session") -> ChildRegistrar:
    return api.child(name, label="Agent", agent_session=True)


def opened_by(api: UserApi, s: ChildRegistrar, name: str = "a") -> View:
    with s.acting():
        return client(api).layout.open(api.buffers.create(name, text="x"), beside=view(api), focus=False)


def at_view(v: View) -> ScopeRef:
    return ScopeRef(ScopeKind.VIEW, v.id)


def test_agent_settings_are_padding_border_radius_and_wrap() -> None:
    assert AGENT_SETTINGS == frozenset({cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS, cs.WRAP})
    assert view_chrome_set.name == "view-chrome-set"


# --- the exception, at the Configuration layer ---------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_session_sets_agent_settings_at_its_own_views_scope_named_in_provenance() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        with s.acting():
            s.in_scope(opened).values.set(cs.VIEW_BORDER, 2)
            s.in_scope(opened).values.set(cs.VIEW_PADDING, (1, 1))
            s.in_scope(opened).values.set(cs.VIEW_RADIUS, 6)
        for setting, value in ((cs.VIEW_BORDER, 2), (cs.VIEW_PADDING, (1, 1)), (cs.VIEW_RADIUS, 6)):
            r = api.settings.resolve(setting, opened)
            assert r.value == value
            assert (r.provenance.source, r.provenance.scope) == (s.owner, at_view(opened))


@pytest.mark.security
@async_test
async def test_a_view_opened_by_a_sessions_descendant_is_its_own() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s.child("helper"))
        with s.acting():
            s.in_scope(opened).values.set(cs.VIEW_BORDER, 2)
        assert api.settings.get(cs.VIEW_BORDER, opened) == 2


@pytest.mark.security
@async_test
async def test_a_view_showing_a_sessions_buffer_is_its_own() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        with s.acting():
            b = api.buffers.create("a", text="x")
        v = view(api)
        v.show(b)
        with s.acting():
            s.in_scope(v).values.set(cs.VIEW_RADIUS, 4)
        assert api.settings.get(cs.VIEW_RADIUS, v) == 4


@pytest.mark.security
@async_test
async def test_a_session_cant_set_agent_settings_at_a_view_it_doesnt_own() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        v = view(api)
        with s.acting(), pytest.raises(ConfigurationRefused):
            s.in_scope(v).values.set(cs.VIEW_BORDER, 2)
        assert api.settings.get(cs.VIEW_BORDER, v) == 0


@pytest.mark.security
@async_test
async def test_a_session_cant_set_another_sessions_view() -> None:
    async with core(setup) as (api, _):
        mine, theirs = session(api, "t-mine"), session(api, "t-theirs")
        opened = opened_by(api, theirs)
        with mine.acting(), pytest.raises(ConfigurationRefused):
            mine.in_scope(opened).values.set(cs.VIEW_BORDER, 2)


@pytest.mark.security
@pytest.mark.parametrize(
    ("setting", "value"),
    [(cs.VIEW_CHROME, False), (cs.SHOW_MODE_LINE, False), (cs.FACE_VIEW_BORDER, cs.FACE_VIEW_BORDER.default),
     (cs.DEDICATED, True)],
    ids=lambda v: getattr(v, "name", ""),
)
@async_test
async def test_a_session_cant_set_other_settings_at_its_own_view(setting, value) -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        with s.acting(), pytest.raises(ConfigurationRefused):
            s.in_scope(opened).values.set(setting, value)


@pytest.mark.security
@pytest.mark.parametrize("setting", sorted(AGENT_SETTINGS, key=lambda s: s.name), ids=lambda s: s.name)
@async_test
async def test_a_session_cant_set_agent_settings_at_global_or_its_buffers_scope(setting) -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        value = setting.default
        with s.acting():
            with pytest.raises(ConfigurationRefused):
                s.values.set(setting, value)
            with pytest.raises(ConfigurationRefused):
                s.in_scope(opened.buffer).values.set(setting, value)


@pytest.mark.security
@async_test
async def test_a_sessions_values_go_when_it_ends() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        with s.acting():
            b = api.buffers.create("a", text="x")
        v = view(api)
        v.show(b)
        with s.acting():
            s.in_scope(v).values.set(cs.VIEW_BORDER, 3)
        s.close()
        await until(lambda: v.buffer.id != b.id)
        r = api.settings.resolve(cs.VIEW_BORDER, v)
        assert r.value == 0 and r.provenance.source != s.owner


# --- view-chrome-set --------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_set_view_chrome_by_a_session_writes_as_the_session_at_its_view() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        with s.acting():
            await api.commands.run(view_chrome_set.with_args(padding_columns=2, padding_rows=1, border=2, radius=8), view=opened)
        for setting, value in ((cs.VIEW_PADDING, (2, 1)), (cs.VIEW_BORDER, 2), (cs.VIEW_RADIUS, 8)):
            r = api.settings.resolve(setting, opened)
            assert r.value == value
            assert (r.provenance.source, r.provenance.scope) == (s.owner, at_view(opened))


@pytest.mark.security
@async_test
async def test_set_view_chrome_by_a_session_at_a_view_it_doesnt_own_is_permission_denied() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        v = view(api)
        with s.acting(), pytest.raises(PermissionDenied):
            await api.commands.run(view_chrome_set.with_args(border=2), view=v)
        assert api.settings.get(cs.VIEW_BORDER, v) == 0


@async_test
async def test_set_view_chrome_none_leaves_a_value_as_it_is() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        with s.acting():
            await api.commands.run(view_chrome_set.with_args(border=2), view=opened)
            await api.commands.run(view_chrome_set.with_args(radius=4), view=opened)
        assert api.settings.get(cs.VIEW_BORDER, opened) == 2
        assert api.settings.get(cs.VIEW_RADIUS, opened) == 4


@async_test
async def test_set_view_chrome_validates_like_the_settings() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        with pytest.raises(ValueError):
            await api.commands.run(view_chrome_set.with_args(border=9), view=v)
        with pytest.raises(ValueError):
            await api.commands.run(view_chrome_set.with_args(padding_columns=5, padding_rows=0), view=v)


@async_test
async def test_set_view_chrome_clear_removes_only_this_writers_values_first() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        await api.commands.run(view_chrome_set.with_args(radius=5), view=opened)  # the user's
        with s.acting():
            await api.commands.run(view_chrome_set.with_args(padding_columns=1, padding_rows=1, border=2), view=opened)
            await api.commands.run(view_chrome_set.with_args(border=1, clear=True), view=opened)
        assert api.settings.get(cs.VIEW_PADDING, opened) == (0, 0)
        border = api.settings.resolve(cs.VIEW_BORDER, opened)
        assert (border.value, border.provenance.source) == (1, s.owner)
        radius = api.settings.resolve(cs.VIEW_RADIUS, opened)
        assert (radius.value, radius.provenance.source) == (5, "user")


@async_test
async def test_set_view_chrome_by_the_user_writes_as_the_user_and_outranks_the_session() -> None:
    async with core(setup) as (api, _):
        s = session(api)
        opened = opened_by(api, s)
        with s.acting():
            await api.commands.run(view_chrome_set.with_args(border=2), view=opened)
        await api.commands.run(view_chrome_set.with_args(border=3), view=opened)
        with s.acting():
            await api.commands.run(view_chrome_set.with_args(border=4), view=opened)
        r = api.settings.resolve(cs.VIEW_BORDER, opened)
        assert (r.value, r.provenance.source, r.provenance.scope) == (3, "user", at_view(opened))


@async_test
async def test_set_view_chrome_by_the_user_works_on_any_view() -> None:
    async with core() as (api, _):
        v = view(api)
        await api.commands.run(view_chrome_set.with_args(padding_columns=1, padding_rows=0), view=v)
        r = api.settings.resolve(cs.VIEW_PADDING, v)
        assert (r.value, r.provenance.source) == ((1, 0), "user")


@async_test
async def test_set_view_chrome_one_padding_half_keeps_the_other() -> None:
    async with core() as (api, _):
        v = view(api)
        api.values.set(cs.VIEW_PADDING, (3, 2))
        await api.commands.run(view_chrome_set.with_args(padding_columns=1), view=v)
        assert api.settings.get(cs.VIEW_PADDING, v) == (1, 2)


@async_test
async def test_set_view_chrome_is_allowed_for_agents_by_the_starter() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        decision = api.agent_permissions.decide(view_chrome_set.name)
        assert (decision.policy, decision.key) == ("allow", view_chrome_set.name)
