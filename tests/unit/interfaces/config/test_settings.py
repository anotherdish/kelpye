"""Interface contract for Settings and SettingValues (config/settings.py, ADR 0006)."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import DEFAULT, USER, Provenance, ScopeKind
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import FONT_SIZE
from kelpye.interfaces.runtime.events import SettingChanged
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from tests.unit.interfaces.harness import async_test, core, file, logged, register, view, workspace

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
    from kelpye.interfaces.config.settings import ConfigurationRefused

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


# --- user_only, update and Resolved.keys ------------------------------------------------


TABLE: Setting[Mapping[str, int]] = Setting("t.table", Mapping, MappingProxyType({"a": 1, "b": 2}), "A Mapping.")
SMALL: Setting[Mapping[str, int]] = Setting(
    "t.small", Mapping, MappingProxyType({"a": 1}), "At most two keys.", validate=lambda v: _at_most_two(v)
)
MINE = Setting("t.mine", int, 1, "Only the user's config code sets it.", workspace="always", user_only=True)
MINE_TABLE: Setting[Mapping[str, int]] = Setting(
    "t.mine-table", Mapping, MappingProxyType({}), "A user_only Mapping.", user_only=True
)


def _at_most_two(v: Any) -> Mapping[str, int]:
    if not isinstance(v, Mapping) or len(v) > 2:
        raise ValueError("at most two keys")
    return MappingProxyType(dict(v))


def declare_tables(api: UserApi) -> None:
    for s in (TABLE, SMALL, MINE, MINE_TABLE):
        api.declare_setting(s)


def with_init(*steps: Callable[[UserApi], Any]) -> Callable[[UserApi], None]:
    """``declare_tables``, then ``steps``, all from ``init.py``."""

    def init(api: UserApi) -> None:
        declare_tables(api)
        for step in steps:
            step(api)

    return init


@async_test
async def test_update_adds_and_replaces_keys_of_the_default() -> None:
    async with core(with_init(lambda api: api.values.update(TABLE, {"b": 3, "c": 4})), attach=False) as (api, _):
        assert dict(api.settings.get(TABLE, GLOBAL)) == {"a": 1, "b": 3, "c": 4}


@async_test
async def test_update_merges_with_this_owners_current_value() -> None:
    steps = (lambda api: api.values.set(TABLE, {"x": 1}), lambda api: api.values.update(TABLE, {"y": 2}))
    async with core(with_init(*steps), attach=False) as (api, _):
        assert dict(api.settings.get(TABLE, GLOBAL)) == {"x": 1, "y": 2}


@async_test
async def test_update_validates_the_merged_mapping_as_a_whole() -> None:
    raised: list[BaseException] = []

    def step(api: UserApi) -> None:
        api.values.update(SMALL, {"b": 2})
        try:
            api.values.update(SMALL, {"c": 3})
        except Exception as e:
            raised.append(e)

    async with core(with_init(step), attach=False) as (api, _):
        assert [type(e) for e in raised] == [ValueError]
        assert dict(api.settings.get(SMALL, GLOBAL)) == {"a": 1, "b": 2}


@async_test
async def test_update_raises_type_error_for_a_setting_whose_default_isnt_a_mapping() -> None:
    async with core(declare, attach=False) as (api, _):
        size: Any = SIZE
        with pytest.raises(TypeError):
            api.values.update(size, {"a": 1})


@async_test
async def test_update_raises_like_set_for_an_undeclared_setting() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.values.update(TABLE, {"a": 1})


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_update_a_setting_value() -> None:
    from kelpye.interfaces.config.settings import ConfigurationRefused

    async with core(declare_tables, attach=False) as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.values.update(TABLE, {"a": 5})
        assert dict(api.settings.get(TABLE, GLOBAL)) == {"a": 1, "b": 2}


@async_test
async def test_resolved_keys_records_where_each_key_was_set() -> None:
    async with core(with_init(lambda api: api.values.update(TABLE, {"c": 3})), attach=False) as (api, _):
        keys = api.settings.resolve(TABLE, GLOBAL).keys
        assert keys is not None and set(keys) == {"a", "b", "c"}
        assert (keys["c"].source, keys["c"].file) == ("user", "init.py")
        assert keys["a"].scope == DEFAULT and keys["a"].file is None


@async_test
async def test_resolved_keys_of_a_mapping_set_whole_all_name_that_set() -> None:
    async with core(with_init(lambda api: api.values.set(TABLE, {"x": 1, "y": 2})), attach=False) as (api, _):
        r = api.settings.resolve(TABLE, GLOBAL)
        assert r.keys is not None and dict(r.keys) == {"x": r.provenance, "y": r.provenance}


@async_test
async def test_resolved_keys_is_none_for_a_value_that_isnt_a_mapping() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        assert api.settings.resolve(SIZE, GLOBAL).keys is None


@async_test
async def test_the_users_config_code_sets_a_user_only_setting() -> None:
    steps = (lambda api: api.values.set(MINE, 2), lambda api: api.values.update(MINE_TABLE, {"k": 1}))
    async with core(with_init(*steps), attach=False) as (api, _):
        r = api.settings.resolve(MINE, GLOBAL)
        assert (r.value, r.provenance.file) == (2, "init.py")
        assert dict(api.settings.get(MINE_TABLE, GLOBAL)) == {"k": 1}


class MineSetter(Plugin):
    """Tries to set ``t.mine`` and update ``t.mine-table``; keeps what it raised."""

    name: ClassVar[str] = "t-mine-setter"
    raised: ClassVar[list[type[BaseException]]] = []

    def activate(self, api: PluginApi) -> None:
        for write in (lambda: api.values.set(MINE, 5), lambda: api.values.update(MINE_TABLE, {"k": 5})):
            try:
                write()
            except Exception as e:
                MineSetter.raised.append(type(e))


@pytest.mark.security
@async_test
async def test_a_plugin_cannot_set_or_update_a_user_only_setting() -> None:
    MineSetter.raised = []
    async with core(with_init(lambda api: api.enable(MineSetter)), attach=False) as (api, _):
        assert MineSetter.raised == [PermissionError, PermissionError]
        assert api.settings.get(MINE, GLOBAL) == 1 and dict(api.settings.get(MINE_TABLE, GLOBAL)) == {}


@pytest.mark.security
@async_test
async def test_a_child_of_the_user_cannot_set_a_user_only_setting() -> None:
    raised: list[type[BaseException]] = []

    def step(api: UserApi) -> None:
        try:
            api.child("helper").values.set(MINE, 5)
        except Exception as e:
            raised.append(type(e))

    async with core(with_init(step), attach=False) as (api, _):
        assert raised == [PermissionError]
        assert api.settings.get(MINE, GLOBAL) == 1


@pytest.mark.security
@async_test
async def test_a_workspace_config_value_for_a_user_only_setting_is_ignored(tmp_path: Path) -> None:
    async with core(declare_tables, attach=False) as (api, _):
        workspace(tmp_path, '"t.mine" = 2\n')
        b = await api.buffers.open(file(tmp_path, "ws/a.txt"))
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        r = api.settings.resolve(MINE, b.scope)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]
