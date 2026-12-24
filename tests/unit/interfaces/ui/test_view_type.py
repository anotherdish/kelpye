"""The View Types a View is in (ui/view_type.py, View.enter, ui.initial_view_types)."""

from __future__ import annotations

import pytest

from kelpye.interfaces.core_settings import INITIAL_VIEW_TYPES
from kelpye.interfaces.runtime.events import ViewTypesChanged
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT, ViewType
from tests.unit.interfaces.harness import (
    INSERT,
    MODAL,
    NORMAL,
    async_test,
    core,
    editing,
    logged,
    no_installed_plugins,
    register_types,
    view,
)
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt, until

REVIEW = ViewType("review")
DIFF = ViewType("diff", parent=REVIEW)


def types(api: UserApi) -> None:
    register_types(api, NORMAL, INSERT, DIFF)


def scheme(*given: ViewType) -> type[Plugin]:
    """A Plugin registering ``given``, whose NORMAL every View starts in."""

    class Scheme(Plugin):
        name = "scheme"

        def activate(self, api: PluginApi) -> None:
            for t in given:
                api.register_view_type(t)
            api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})

    return Scheme


# --- entering and leaving ------------------------------------------------------------------


@async_test
async def test_a_view_is_in_one_type_of_a_family_and_in_its_ancestors() -> None:
    async with core(types) as (api, _):
        v = view(api)
        v.enter(NORMAL)
        v.enter(INSERT)
        assert v.types == (INSERT,)
        assert v.active(MODAL) == v.active(INPUT) == INSERT and v.active(NORMAL) is None
        assert [s for s in v.scope_path if isinstance(s, ViewType)] == [INSERT, MODAL, INPUT]
        v.enter(LIVE_INPUT)
        assert v.types == (LIVE_INPUT,) and v.active(MODAL) is None


@async_test
async def test_a_family_entered_later_goes_first_and_changing_type_keeps_its_place() -> None:
    async with core(types) as (api, _):
        v = view(api)
        v.enter(NORMAL)
        v.enter(DIFF)
        assert v.types == (DIFF, NORMAL)
        v.enter(INSERT)
        assert v.types == (DIFF, INSERT)
        v.leave(INPUT)  # whichever of its types the View is in
        assert v.types == (DIFF,)
        v.enter(INSERT)
        assert v.types == (INSERT, DIFF)


@async_test
async def test_each_change_is_published_once() -> None:
    async with core(types) as (api, _):
        v = view(api)
        v.enter(NORMAL)
        v.enter(NORMAL)
        v.enter(INSERT)
        v.leave(NORMAL)  # not in it
        v.leave(INSERT)
        got = [(r.event.types, r.event.entered, r.event.left) for r in logged(api, ViewTypesChanged)]
        assert got == [((NORMAL,), (NORMAL,), ()), ((INSERT,), (INSERT,), (NORMAL,)), ((), (), (INSERT,))]


@async_test
async def test_enter_refuses_names_unregistered_types_and_two_of_a_family() -> None:
    async with core(types) as (api, _):
        v = view(api)
        with pytest.raises(TypeError):
            v.enter("normal")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            v.enter(ViewType("unknown"))
        with pytest.raises(ValueError):
            v.enter(NORMAL, LIVE_INPUT)
        assert v.types == ()


@pytest.mark.security
@async_test
async def test_an_agent_may_change_view_types_but_not_a_secret_prompts() -> None:
    async with core(lambda api: (editing(api), types(api))) as (api, _):
        who = api.child("session-1", label="Agent", agent_session=True)
        with who.acting():
            view(api).enter(NORMAL)
        assert view(api).types == (NORMAL,)
        await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        prompt = client(api).prompt.active
        assert prompt is not None
        asking = prompt.view
        before = asking.types
        with who.acting():
            with pytest.raises(PermissionError):
                asking.enter(NORMAL)
            with pytest.raises(PermissionError):
                asking.leave(INPUT)
        assert asking.types == before
        client(api).prompt.cancel()


@pytest.mark.security
@async_test
async def test_a_type_entered_on_the_idle_prompt_is_gone_when_a_secret_is_asked() -> None:
    async with core(lambda api: (editing(api), types(api))) as (api, _):
        idle = client(api).layout.prompt_view  # type: ignore[attr-defined]
        with api.child("session-1", label="Agent", agent_session=True).acting():
            idle.enter(DIFF)
        await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        prompt = client(api).prompt.active
        assert prompt is not None and prompt.view.types == ()
        client(api).prompt.cancel()


# --- registering ------------------------------------------------------------------------------


@async_test
async def test_disabling_a_plugin_takes_its_types_from_every_view() -> None:
    plugin = scheme(MODAL, NORMAL)
    async with core(lambda api: api.enable(plugin)) as (api, _):
        v = view(api)
        assert v.types == (NORMAL,)
        api.disable(plugin)
        assert v.types == () and api.view_types.get("normal") is None


@async_test
async def test_a_type_is_registered_once_after_its_parent() -> None:
    async with core(lambda api: api.enable(scheme(MODAL, NORMAL))) as (api, _):
        with pytest.raises(ValueError):
            api.register_view_type(NORMAL)  # the Plugin's
        with pytest.raises(ValueError):
            api.register_view_type(LIVE_INPUT)  # the core's
        with pytest.raises(ValueError):
            api.register_view_type(DIFF)  # REVIEW isn't registered


@async_test
async def test_a_type_goes_with_its_parent_and_returns_with_it() -> None:
    class Parent(Plugin):
        name = "parent"

        def activate(self, api: PluginApi) -> None:
            api.register_view_type(REVIEW)

    async with core(lambda api: (api.enable(Parent), api.register_view_type(DIFF))) as (api, _):
        v = view(api)
        v.enter(DIFF)
        api.disable(Parent)
        assert v.types == () and api.view_types.get("diff") is None
        api.enable(Parent)
        v.enter(DIFF)
        assert v.types == (DIFF,)


@async_test
async def test_types_survive_a_reload_even_where_the_shown_buffer_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)  # so the Reload imports no package again

    class Panel(Plugin):
        name = "panel"

        def activate(self, api: PluginApi) -> None:
            api.buffers.create("*panel*")

    async def init(api: UserApi) -> None:
        apis.append(api)
        api.enable(Panel)
        api.enable(scheme(MODAL, NORMAL, INSERT))

    apis: list[UserApi] = []
    async with core(init) as (api, _):
        kept = view(api)
        kept.show(api.core.buffers.create_unowned("kept"))  # type: ignore[attr-defined]
        kept.enter(INSERT)
        panel = api.buffers.named("*panel*")
        assert panel is not None
        gone = client(api).layout.open(panel)
        await api.commands.run("config-reload", view=kept)
        await until(lambda: len(apis) == 2 and gone.buffer is not panel and gone.types == (NORMAL,))
        assert kept.types == (INSERT,)


# --- ui.initial_view_types ----------------------------------------------------------------------


@async_test
async def test_none_leaves_a_family_and_others_stay() -> None:
    async with core(types) as (api, _):
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: None})
        v = view(api)
        v.enter(DIFF)
        v.enter(NORMAL)
        v.show(api.buffers.create("other"))
        assert v.types == (DIFF,)
