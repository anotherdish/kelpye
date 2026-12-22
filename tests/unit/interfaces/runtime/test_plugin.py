"""Interface contract for Plugins, the ``user`` Plugin and their lifecycle
(runtime/plugin.py, ui/client.py ``start_core``/``Core``).
"""

from __future__ import annotations

from kelpye_core_plugins import starter

import asyncio
from collections.abc import Callable
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core import core as core_module
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.command import Invocation, Next, command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.client import start_core
from kelpye.interfaces.ui.keymap import KeyBind, Unbound, parse_keys
from tests.unit.interfaces.harness import HELLO, async_test, core, register, view
from kelpye.interfaces.ui.keymap import KeyState

NORMAL = KeyState("normal")



def plugin(
    plugin_name: str,
    activate: Callable[[PluginApi], None] = lambda api: None,
    requires: tuple[type[Plugin], ...] = (),
    log: list[str] | None = None,
) -> type[Plugin]:
    class P(Plugin):
        name: ClassVar[str] = plugin_name

        def activate(self, api: PluginApi) -> None:
            if log is not None:
                log.append(plugin_name)
            activate(api)

    P.requires = requires
    return P


def fn_named(name: str) -> Callable[[], str]:
    @command(name)
    def fn() -> str:
        return name

    return fn


# --- the user Plugin ------------------------------------------------------------------


@async_test
async def test_init_is_the_user_plugin() -> None:
    def setup(api: UserApi) -> None:
        register(api, lambda: None, "t-mine")

    async with core(setup, attach=False) as (api, _):
        assert api.owner == "user"
        spec = api.commands.get("t-mine")
        assert spec is not None and spec.provenance.source == "user"


@async_test
async def test_init_without_the_starter_is_a_bare_core() -> None:
    async with core() as (api, _):
        # Only the core's own Commands (implementations/core/builtins.py).
        assert {c.provenance.source for c in api.commands.all()} == {"core"}
        assert isinstance(api.keys.resolve(parse_keys("a"), view(api)), Unbound)


@async_test
async def test_failed_init_shows_traceback_and_falls_back_to_the_starter() -> None:
    def setup(api: UserApi) -> None:
        register(api, lambda: None, "t-mine")
        raise RuntimeError("boom in init")

    async with core(setup) as (api, _):
        assert api.commands.get("t-mine") is None
        shown = view(api).buffer
        assert shown.name == "*init*"
        assert "boom in init" in str(shown.text) and "config-reload" in str(shown.text)
        # The starter ran for the user, so the editor still works.
        assert api.commands.get("evil-operator-apply") is not None


@async_test
async def test_failed_init_after_the_starter_still_ends_with_the_starter() -> None:
    def setup(api: UserApi) -> None:
        starter.activate(api)
        raise RuntimeError("late boom")

    async with core(setup) as (api, _):
        assert view(api).buffer.name == "*init*"
        assert api.commands.get("evil-operator-apply") is not None
        assert api.keys.resolve(parse_keys("SPC f f"), None, NORMAL) != Unbound()


@async_test
async def test_first_view_shows_scratch() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        assert b.name == "*scratch*"
        assert b.owner is None
        assert b.location is None


# --- enable and disable -----------------------------------------------------------------


@async_test
async def test_enable_activates_requires_first() -> None:
    log: list[str] = []
    b = plugin("b", log=log)
    a = plugin("a", requires=(b,), log=log)
    async with core(lambda api: api.enable(a), attach=False) as (api, _):
        assert log == ["b", "a"]
        api.enable(a)
        assert log == ["b", "a"]


@async_test
async def test_enable_rejects_what_is_not_a_plugin_class() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.enable("p")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            api.enable(plugin("p")())  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            api.enable(plugin(""))
        with pytest.raises(ValueError):
            api.enable(plugin("user"))


@async_test
async def test_enable_rejects_a_different_class_with_an_enabled_name() -> None:
    first, second = plugin("p"), plugin("p")

    class Other(Plugin):
        name: ClassVar[str] = "p"

        def activate(self, api: PluginApi) -> None:
            pass

    async with core(lambda api: api.enable(first), attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.enable(Other)
        with pytest.raises(ValueError):
            api.disable(Other)
        # A copy with the same module and qualified name is still another class.
        with pytest.raises(ValueError):
            api.enable(second)
        assert api.core.plugins.enabled() == ["p"]


@async_test
async def test_enable_config_from_init_py_sets_user_values() -> None:
    x = Setting("p.x", int, 0, "", read_at="global")
    p = plugin("p", lambda api: api.declare_setting(x))
    async with core(lambda api: api.enable(p, x=3), attach=False) as (api, _):
        r = api.settings.resolve(x)
        assert (r.value, r.provenance.scope) == (3, GLOBAL)
        assert r.provenance.source == "user"


@async_test
async def test_enable_unknown_config_key_raises_keyerror() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.enable(plugin("p"), nope=1)


@pytest.mark.security
@async_test
async def test_failed_activate_removes_everything_it_registered() -> None:
    def activate(api: PluginApi) -> None:
        api.register_command(fn_named("bad-cmd"))
        api.declare_setting(Setting("bad.x", int, 0, "", read_at="global"))
        api.keymap.bind(KeyBind("C-c b", "bad-cmd"))
        api.buffers.create("bad-buffer")
        raise RuntimeError("boom")

    def setup(api: UserApi) -> None:
        try:
            api.enable(plugin("bad", activate))
        except Exception:
            pass

    async with core(setup, attach=False) as (api, _):
        assert api.commands.get("bad-cmd") is None
        assert api.settings.find("bad.x") is None
        assert isinstance(api.keys.resolve(parse_keys("C-c b"), None), Unbound)
        assert all(b.name != "bad-buffer" for b in api.buffers.all())


@pytest.mark.security
@async_test
async def test_redefined_command_shadows_and_unload_restores() -> None:
    p = plugin("p", lambda api: api.register_command(fn_named("t-x")))

    def setup(api: UserApi) -> None:
        api.register_command(fn_named("t-x"))
        api.enable(p)

    async with core(setup, attach=False) as (api, _):
        spec = api.commands.get("t-x")
        assert spec is not None and spec.provenance.source == "p"
        assert spec.shadows is not None and spec.shadows.provenance.source == "user"
        api.disable(p)
        spec = api.commands.get("t-x")
        assert spec is not None and spec.provenance.source == "user"


@async_test
async def test_register_command_rejects_unmarked_function() -> None:
    def plain() -> None:
        pass

    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_command(plain)


@async_test
async def test_register_command_rejects_unattended_parameter() -> None:
    @command("t-bad")
    def bad(unattended: bool = False) -> None:
        pass

    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_command(bad)
        assert api.commands.get("t-bad") is None


@async_test
async def test_disable_removes_what_the_plugin_registered() -> None:
    seen: list[str] = []

    async def mw(inv: Invocation, nxt: Next) -> Any:
        seen.append(inv.spec.name)
        return await nxt(inv)

    def activate(api: PluginApi) -> None:
        api.register_command(fn_named("p-cmd"))
        api.add_middleware(mw)
        api.keymap.bind(KeyBind("C-c p", "p-cmd"))

    p = plugin("p", activate)
    async with core(lambda api: api.enable(p), attach=False) as (api, _):
        name = register(api, lambda: None, "t-noop")
        api.disable(p)
        await api.commands.run(name)
        assert seen == []
        assert api.commands.get("p-cmd") is None
        assert isinstance(api.keys.resolve(parse_keys("C-c p"), None), Unbound)


@async_test
async def test_disable_unloads_dependents_first() -> None:
    b = plugin("b", lambda api: api.register_command(fn_named("b-cmd")))
    a = plugin("a", lambda api: api.register_command(fn_named("a-cmd")), requires=(b,))
    async with core(lambda api: api.enable(a), attach=False) as (api, _):
        api.disable(b)
        assert api.commands.get("a-cmd") is None
        assert api.commands.get("b-cmd") is None


@async_test
async def test_disable_not_enabled_does_nothing() -> None:
    async with core(attach=False) as (api, _):
        api.disable(plugin("a"))


@async_test
async def test_disable_user_raises() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.disable(plugin("user"))


@async_test
async def test_plugin_can_be_enabled_again_after_disable() -> None:
    log: list[str] = []
    a = plugin("a", log=log)
    async with core(lambda api: api.enable(a), attach=False) as (api, _):
        api.disable(a)
        api.enable(a)
        assert log == ["a", "a"]


# --- patches and shutdown ------------------------------------------------------------------


class Thing:
    def f(self) -> str:
        return "original"


@async_test
async def test_patch_wraps_lists_and_is_undone_on_close() -> None:
    thing = Thing()
    original = thing.f
    c = await start_core(config_dir=None, init=lambda api: api.patch(thing, "f", lambda orig: lambda: "patched"))
    try:
        assert thing.f() == "patched"
    finally:
        await c.close()
        await c.close()
    assert thing.f() == original()


@async_test
async def test_patches_lists_each_patch() -> None:
    thing = Thing()
    async with core(lambda api: api.patch(thing, "f", lambda orig: lambda: "patched"), attach=False) as (api, _):
        [p] = api.patches()
        assert p.replacement() == "patched"
        assert p.original() == "original"


@async_test
async def test_core_close_unloads_plugins() -> None:
    closed: list[str] = []

    def activate(api: PluginApi) -> None:
        async def wait() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                closed.append("p")

        api.spawn_task(wait(), name="wait")

    p = plugin("p", activate)
    c = await start_core(config_dir=None, init=lambda api: api.enable(p))
    await c.attach(HELLO)
    await c.close()
    assert closed == ["p"]


SEEN = Setting("seen.x", int, 7, "", read_at="global")


def reads_its_setting_on_cancel(seen: list[int]) -> type[Plugin]:
    """A Plugin whose task's cancellation cleanup reads the Plugin's own Setting."""

    def activate(api: PluginApi) -> None:
        api.declare_setting(SEEN)

        async def wait() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                seen.append(api.settings.get(SEEN))

        api.spawn_task(wait(), name="wait")

    return plugin("seen", activate)


@async_test
async def test_close_cancels_plugin_tasks_while_the_plugin_is_loaded() -> None:
    seen: list[int] = []
    p = reads_its_setting_on_cancel(seen)
    c = await start_core(config_dir=None, init=lambda api: api.enable(p))
    await asyncio.sleep(0)  # the task starts
    await c.close()
    assert seen == [7]


@async_test
async def test_a_task_ignoring_cancellation_holds_close_only_for_the_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core_module, "TASK_GRACE", 0.1)
    release = asyncio.Event()

    async def stubborn() -> None:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    c = await start_core(config_dir=None, init=lambda api: api.enable(
        plugin("stubborn", lambda api: api.spawn_task(stubborn(), name="stubborn"))))
    async with asyncio.timeout(2):
        await c.close()
    release.set()
    await asyncio.sleep(0)


# --- finding Views and Clients ------------------------------------------------------------------


@async_test
async def test_view_and_client_for_round_trip() -> None:
    async with core() as (api, _):
        v = view(api)
        assert api.view(v.id) is v
        client = api.client_for(v)
        assert client is not None and client.view == v


@async_test
async def test_no_active_client_without_attach() -> None:
    async with core(attach=False) as (api, _):
        assert api.active_client() is None


# --- warnings and errors during a load -------------------------------------------------------------------------


def init_report(api: UserApi) -> str:
    return "".join(str(b.text) for b in api.buffers.all() if b.name == "*init*")


@async_test
async def test_a_warning_during_a_load_is_in_the_init_report_under_the_plugin() -> None:
    def activate(api: PluginApi) -> None:
        api.notifications.notify("t-first", Level.WARNING)
        api.notifications.notify("t-not-listed", Level.INFO)
        with api.child("t-helper", label="Helper").acting():
            api.notifications.notify("t-from-child", Level.ERROR)

    warner = plugin("t-warner", activate)
    async with core(lambda api: api.enable(warner), attach=False) as (api, _):
        report = init_report(api)
        assert report.index("t-warner") < report.index("t-first") < report.index("t-from-child")
        assert "t-not-listed" not in report


@async_test
async def test_a_warning_after_a_load_is_shown_in_the_active_clients_echo_area() -> None:
    from tests.unit.interfaces.ui.ui_helpers import until

    held: dict[str, PluginApi] = {}
    warner = plugin("t-warner", lambda api: held.update(api=api))
    async with core(lambda api: api.enable(warner)) as (api, d):
        assert d is not None
        held["api"].notifications.notify("t-late warning", Level.WARNING)
        await until(lambda: d.frame is not None and "t-late warning" in d.echo())
        assert "t-late" not in init_report(api)


@async_test
async def test_a_labelled_actors_warning_carries_its_owner_label() -> None:
    from tests.unit.interfaces.ui.ui_helpers import until

    held: dict[str, PluginApi] = {}
    warner = plugin("t-warner", lambda api: held.update(api=api))
    async with core(lambda api: api.enable(warner)) as (api, d):
        assert d is not None
        papi = held["api"]
        with papi.child("t-helper", label="Helper").acting():
            papi.notifications.notify("t-labelled", Level.WARNING)
        await until(lambda: d.frame is not None and "t-labelled" in d.echo())
        echo = d.echo()
        assert "Helper" in echo and echo.index("Helper") < echo.index("t-labelled")
