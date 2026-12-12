"""Interface contract for Settings and SettingValues (config/settings.py, ADR 0006)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any, ClassVar

import pytest

from pye.interfaces.config.scope import DEFAULT, USER, Provenance, ScopeKind
from pye.interfaces.config.settings import Setting
from pye.interfaces.core_settings import FONT_SIZE
from pye.interfaces.runtime.events import SettingChanged
from pye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from tests.unit.interfaces.harness import async_test, core, logged, register, view

SIZE = Setting("t.size", int, 1, "A test Setting.")
MODE = Setting(
    "t.mode", str, "a", "Validated.", validate=lambda v: v if v in ("a", "b") else _bad(v)
)
GLOBAL = (USER, DEFAULT)


def _bad(v: Any) -> str:
    raise ValueError(f"bad: {v!r}")


def declare(api: UserApi) -> None:
    api.declare_setting(SIZE)
    api.declare_setting(MODE)


_step = itertools.count()


async def drained(api: PluginApi, fn: Callable[[], Any]) -> Any:
    """Run ``fn`` as a command, so the Events it publishes have been
    delivered to sync callbacks when this returns (``Commands.run``).
    """
    return await api.commands.run(register(api, lambda: fn(), f"t-step-{next(_step)}"))


def setter(plugin_name: str, value: int) -> type[Plugin]:
    class Setter(Plugin):
        name: ClassVar[str] = plugin_name

        def activate(self, api: PluginApi) -> None:
            api.values.set(SIZE, value)

    return Setter


# --- resolution ----------------------------------------------------------------


@async_test
async def test_default_when_unset_has_declarer_provenance() -> None:
    async with core(declare, attach=False) as (api, _):
        r = api.settings.resolve(SIZE, GLOBAL)
        assert r.value == 1
        assert r.provenance == Provenance("user", DEFAULT)
        assert r.shadowed == () and r.ignored == ()


@async_test
async def test_get_is_resolve_value() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        assert api.settings.get(SIZE, GLOBAL) == api.settings.resolve(SIZE, GLOBAL).value == 2


@async_test
async def test_most_specific_scope_wins() -> None:
    async with core(declare) as (api, _):
        b = api.buffers.create("b")
        v = view(api)
        v.show(b)
        api.values.set(SIZE, 2)
        api.values.set(SIZE, 3, at=b.scope[0])
        api.values.set(SIZE, 4, at=v.scope[0])
        assert api.settings.get(SIZE, GLOBAL) == 2
        assert api.settings.get(SIZE, b.scope) == 3
        assert api.settings.get(SIZE, v.scope) == 4
        assert api.settings.resolve(SIZE, v.scope).provenance.scope.kind is ScopeKind.VIEW


@async_test
async def test_user_beats_plugin_at_same_scope_and_loser_is_shadowed() -> None:
    def setup(api: UserApi) -> None:
        declare(api)
        api.values.set(SIZE, 5)
        api.enable(setter("p", 7))  # sets 7 later than the user did

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(SIZE, GLOBAL)
        assert (r.value, r.provenance.source) == (5, "user")
        assert [(s.value, s.provenance.source) for s in r.shadowed] == [(7, "p")]


@async_test
async def test_newest_plugin_value_wins_among_plugins() -> None:
    def setup(api: UserApi) -> None:
        declare(api)
        api.enable(setter("p", 7))
        api.enable(setter("q", 8))

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(SIZE, GLOBAL)
        assert (r.value, r.provenance.source) == (8, "q")
        assert [s.provenance.source for s in r.shadowed] == ["p"]


@pytest.mark.security
@async_test
async def test_users_child_does_not_get_user_priority() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        api.child("c").values.set(SIZE, 3)
        r = api.settings.resolve(SIZE, GLOBAL)
        assert (r.value, r.provenance.source) == (2, "user")
        assert [(s.value, s.provenance.source) for s in r.shadowed] == [(3, "user:c")]


@async_test
async def test_resolve_undeclared_raises_keyerror() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.settings.resolve(Setting("t.nope", int, 0, ""), GLOBAL)


# --- writing -------------------------------------------------------------------


@async_test
async def test_set_uses_validate_when_given() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(MODE, "b")
        assert api.settings.get(MODE, GLOBAL) == "b"
        with pytest.raises(ValueError):
            api.values.set(MODE, "z")
        assert api.settings.get(MODE, GLOBAL) == "b"


@async_test
async def test_set_checks_isinstance_without_validate() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.values.set(SIZE, "2")  # type: ignore[arg-type]
        assert api.settings.get(SIZE, GLOBAL) == 1


@async_test
async def test_set_undeclared_raises_keyerror() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.values.set(Setting("t.nope", int, 0, ""), 1)


@async_test
async def test_set_at_closed_target_raises() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        ref = b.scope[0]
        api.buffers.close(b)
        with pytest.raises(ValueError):
            api.values.set(SIZE, 3, at=ref)


@async_test
async def test_unset_restores_lower_value() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        api.values.set(SIZE, 2)
        api.values.set(SIZE, 3, at=b.scope[0])
        api.values.unset(SIZE, at=b.scope[0])
        assert api.settings.get(SIZE, b.scope) == 2
        api.values.unset(SIZE)
        assert api.settings.get(SIZE, b.scope) == 1


@async_test
async def test_values_removed_when_owner_goes_away() -> None:
    async with core(declare, attach=False) as (api, _):
        c = api.child("c")
        c.values.set(SIZE, 9)
        assert api.settings.get(SIZE, GLOBAL) == 9
        c.close()
        assert api.settings.get(SIZE, GLOBAL) == 1


@async_test
async def test_values_at_buffer_removed_when_buffer_closes() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        path = b.scope
        api.values.set(SIZE, 3, at=path[0])
        api.buffers.close(b)
        assert api.settings.get(SIZE, path) == 1


# --- SettingChanged --------------------------------------------------------------


@async_test
async def test_setting_changed_only_when_effective_value_changes() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        api.values.set(SIZE, 2)
        b = api.buffers.create("b")
        api.values.set(SIZE, 2, at=b.scope[0])  # same effective value there
        changes = [r.event for r in logged(api, SettingChanged) if r.event.setting == SIZE]
        assert len(changes) == 1
        assert changes[0].at == USER


@async_test
async def test_setting_changed_reaches_buffer_scoped_subscriber() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        heard: list[SettingChanged] = []
        api.at(b.scope[0]).subscribe(SettingChanged, lambda r: heard.append(r.event))
        await drained(api, lambda: api.values.set(SIZE, 2))
        assert [e.setting for e in heard] == [SIZE]


# --- declarations ------------------------------------------------------------------


@async_test
async def test_declare_setting_duplicate_raises() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.declare_setting(Setting("t.size", str, "", "Same name."))


@async_test
async def test_declared_and_find() -> None:
    async with core(declare, attach=False) as (api, _):
        assert api.settings.find("t.size") == SIZE
        assert api.settings.find("t.nope") is None
        assert SIZE in api.settings.declared()
        assert api.settings.find(FONT_SIZE.name) == FONT_SIZE


@async_test
async def test_declarations_removed_with_declaring_plugin() -> None:
    class Declarer(Plugin):
        name: ClassVar[str] = "d"

        def activate(self, api: PluginApi) -> None:
            api.declare_setting(Setting("d.x", int, 0, ""))

    async with core(lambda api: api.enable(Declarer), attach=False) as (api, _):
        assert api.settings.find("d.x") is not None
        api.disable(Declarer)
        assert api.settings.find("d.x") is None


# --- Agent Sessions (ADR 0009) -------------------------------------------------------


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_set_or_unset_a_setting_value():
    from pye.interfaces.config.settings import ConfigurationRefused

    async with core(declare, attach=False) as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        api.values.set(SIZE, 2)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.values.set(SIZE, 5)
            with pytest.raises(ConfigurationRefused):
                api.values.unset(SIZE)
        assert api.settings.get(SIZE, GLOBAL) == 2


@async_test
async def test_a_plain_child_owner_can_still_set_values():
    async with core(declare, attach=False) as (api, _):
        c = api.child("helper")
        c.values.set(SIZE, 4)
        assert api.settings.get(SIZE, GLOBAL) == 4
