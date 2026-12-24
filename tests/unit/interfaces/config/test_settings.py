"""Interface contract for Settings and SettingValues (config/settings.py)."""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, ScopeKind, directory
from kelpye.interfaces.config.settings import ReadAt, Setting
from kelpye.interfaces.core_settings import FONT_SIZE
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.events import SettingChanged
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from tests.unit.interfaces.harness import async_test, core, file, logged, register, view, workspace

SIZE = Setting("t.size", int, 1, "A test Setting.", read_at="view")
MODE = Setting(
    "t.mode", str, "a", "Validated.", read_at="global", validate=lambda v: v if v in ("a", "b") else _bad(v)
)
PER_BUFFER = Setting("t.per-buffer", int, 1, "Read per Buffer.", read_at="buffer")
ONE = Setting("t.one", int, 1, "Read globally.", read_at="global")


def _bad(v: Any) -> str:
    raise ValueError(f"bad: {v!r}")


def declare(api: UserApi) -> None:
    for s in (SIZE, MODE, PER_BUFFER, ONE):
        api.declare_setting(s)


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
async def test_default_provenance_has_no_scope() -> None:
    async with core(declare, attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert r.value == 1
        assert (r.provenance.source, r.provenance.scope) == ("user", None)  # no Scope; the declarer is the source
        assert r.stack == () and r.ignored == ()


@async_test
async def test_get_is_resolve_value() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        assert api.settings.get(SIZE) == api.settings.resolve(SIZE).value == 2


@async_test
async def test_most_specific_scope_wins() -> None:
    async with core(declare) as (api, _):
        b = api.buffers.create("b")
        v = view(api)
        v.show(b)
        api.values.set(SIZE, 2)
        api.in_scope(b).values.set(SIZE, 3)
        api.in_scope(v).values.set(SIZE, 4)
        assert api.settings.get(SIZE) == 2
        assert api.settings.get(SIZE, b) == 3
        assert api.settings.get(SIZE, v) == 4
        scope = api.settings.resolve(SIZE, v).provenance.scope
        assert scope is not None and scope.kind is ScopeKind.VIEW


@async_test
async def test_user_beats_plugin_at_same_scope_and_loser_is_shadowed() -> None:
    def setup(api: UserApi) -> None:
        declare(api)
        api.values.set(SIZE, 5)
        api.enable(setter("p", 7))  # sets 7 later than the user did

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert (r.value, r.provenance.source) == (5, "user")
        assert [(s.value, s.provenance.source) for s in r.stack[1:]] == [(7, "p")]


@async_test
async def test_the_later_enabled_plugins_value_wins_among_plugins() -> None:
    """The order is enable order, not write order: see test_layers.py."""
    def setup(api: UserApi) -> None:
        declare(api)
        api.enable(setter("p", 7))
        api.enable(setter("q", 8))

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert (r.value, r.provenance.source) == (8, "q")
        assert [s.provenance.source for s in r.stack[1:]] == ["p"]


@pytest.mark.security
@async_test
async def test_users_child_does_not_get_user_priority() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        api.child("c").values.set(SIZE, 3)
        r = api.settings.resolve(SIZE)
        assert (r.value, r.provenance.source) == (2, "user")
        assert [(s.value, s.provenance.source) for s in r.stack[1:]] == [(3, "user:c")]


@async_test
async def test_resolve_undeclared_raises_keyerror() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.settings.resolve(Setting("t.nope", int, 0, "", read_at="global"))


# --- read_at and at= --------------------------------------------------------------


def test_setting_requires_read_at() -> None:
    with pytest.raises(TypeError):
        Setting("t.x", int, 0, "No read_at.")  # type: ignore[call-arg]


@pytest.mark.parametrize("policy", ["never", "trusted", "always"])
def test_a_globally_read_setting_takes_no_workspace_policy(policy: Any) -> None:
    """No directory file ever sets a globally read Setting, so a policy on
    one would be dead; ``workspace`` stays None."""
    with pytest.raises(ValueError):
        Setting("t.x", int, 0, "", read_at="global", workspace=policy)
    assert Setting("t.x", int, 0, "", read_at="global").workspace is None
    assert Setting("t.x", int, 0, "", read_at="directory", workspace=policy).workspace == policy


# One Mapping Setting per ReadAt, so set, update and unset can all be tried.
READ_ATS: tuple[ReadAt, ...] = ("global", "directory", "buffer", "view")
BY_READ_AT: dict[str, Setting[Mapping[str, int]]] = {
    r: Setting(f"t.read-at-{r}", Mapping, MappingProxyType({}), "", read_at=r, merge=True) for r in READ_ATS
}
LEVELS = ("view", "buffer", "directory", "buffer_type", "global")
ALLOWED = {
    "global": {"global"},
    "directory": {"directory", "global"},
    "buffer": {"buffer", "directory", "buffer_type", "global"},
    "view": set(LEVELS),
}
WRITES: dict[str, Callable[[Registrar, Setting[Mapping[str, int]]], None]] = {
    "set": lambda r, s: r.values.set(s, {"k": 1}),
    "update": lambda r, s: r.values.update(s, {"k": 1}),
    "unset": lambda r, s: r.values.unset(s),
}


@pytest.mark.parametrize("write", list(WRITES))
@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("read_at", READ_ATS)
@async_test
async def test_writes_succeed_exactly_at_levels_read_at_reads(read_at: str, level: str, write: str) -> None:
    async with core(lambda api: api.declare_setting(BY_READ_AT[read_at])) as (api, _):
        v = view(api)
        registrar = {
            "view": lambda: api.in_scope(v),
            "buffer": lambda: api.in_scope(v.buffer),
            "directory": lambda: api.in_scope(Location(LOCAL, PurePosixPath("/a"))),
            "buffer_type": lambda: api.in_scope(v.buffer.type),
            "global": lambda: api,
        }[level]()
        if level in ALLOWED[read_at]:
            WRITES[write](registrar, BY_READ_AT[read_at])
        else:
            with pytest.raises(ValueError) as raised:
                WRITES[write](registrar, BY_READ_AT[read_at])
            assert all(part in str(raised.value) for part in (BY_READ_AT[read_at].name, read_at, "user"))


@async_test
async def test_get_without_at_resolves_globally() -> None:
    async with core(declare) as (api, _):
        b = api.buffers.create("b")
        api.values.set(SIZE, 2)
        api.in_scope(b).values.set(SIZE, 3)
        r = api.settings.resolve(SIZE)
        assert (r.value, r.provenance.scope) == (2, GLOBAL)


@async_test
async def test_get_at_view_reads_view_then_buffer_path() -> None:
    async with core(declare) as (api, _):
        v = view(api)
        b = v.buffer
        api.in_scope(b).values.set(SIZE, 3)
        r = api.settings.resolve(SIZE, v)
        assert (r.value, r.provenance.scope) == (3, b.scope[0])
        api.in_scope(v).values.set(SIZE, 4)
        r = api.settings.resolve(SIZE, v)
        assert (r.value, r.provenance.scope) == (4, v.scope[0])
        assert [s.value for s in r.stack[1:]] == [3]


@async_test
async def test_buffer_setting_at_view_skips_view_level() -> None:
    async with core(declare) as (api, _):
        v = view(api)
        api.in_scope(v.buffer).values.set(PER_BUFFER, 3)
        r = api.settings.resolve(PER_BUFFER, v)
        assert (r.value, r.provenance.scope) == (3, v.buffer.scope[0])


@async_test
async def test_global_setting_ignores_specific_at() -> None:
    async with core(declare) as (api, _):
        v = view(api)
        api.values.set(ONE, 2)
        for at in (v, v.buffer, Location(LOCAL, PurePosixPath("/a/b"))):
            r = api.settings.resolve(ONE, at)
            assert (r.value, r.provenance.scope) == (2, GLOBAL), at


@async_test
async def test_get_at_directory_location_reads_directory_chain() -> None:
    async with core(declare, attach=False) as (api, _):
        api.in_scope(directory(LOCAL, "/a")).values.set(SIZE, 5)
        r = api.settings.resolve(SIZE, Location(LOCAL, PurePosixPath("/a/b")))
        assert (r.value, r.provenance.scope) == (5, directory(LOCAL, "/a"))
        assert api.settings.get(SIZE, Location(LOCAL, PurePosixPath("/c"))) == 1
        api.in_scope(Location(LOCAL, PurePosixPath("/a/b"))).values.set(SIZE, 6)
        r = api.settings.resolve(SIZE, Location(LOCAL, PurePosixPath("/a/b")))  # the Location's own directory
        assert (r.value, r.provenance.scope) == (6, directory(LOCAL, "/a/b"))


MARKDOWN = BufferType("t-markdown", "Markdown", parent=TEXT)
AT_DIRECTORY = Setting("t.at-directory", int, 1, "Read at a directory.", read_at="directory")


def declare_with_type(api: UserApi) -> None:
    declare(api)
    api.declare_setting(AT_DIRECTORY)
    api.register_buffer_type(MARKDOWN)


@async_test
async def test_get_at_buffer_type_reads_its_lineage_then_global() -> None:
    async with core(declare_with_type, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        assert api.settings.get(SIZE, MARKDOWN) == 2
        api.in_scope(TEXT).values.set(SIZE, 3)
        r = api.settings.resolve(SIZE, MARKDOWN)
        assert (r.value, r.provenance.scope) == (3, TEXT.scope)
        api.in_scope(MARKDOWN).values.set(PER_BUFFER, 4)
        r = api.settings.resolve(PER_BUFFER, MARKDOWN)
        assert (r.value, r.provenance.scope) == (4, MARKDOWN.scope)


@async_test
async def test_get_at_buffer_type_reads_no_buffer_or_directory_values() -> None:
    async with core(declare_with_type, attach=False) as (api, _):
        b = api.buffers.create("b", type=MARKDOWN)
        api.in_scope(b).values.set(SIZE, 5)
        api.in_scope(b.directory).values.set(SIZE, 6)
        assert api.settings.get(SIZE, MARKDOWN) == 1


@async_test
async def test_get_at_buffer_type_of_a_global_or_directory_setting_reads_global_only() -> None:
    """A BufferType's path holds no DIRECTORY Scope, so a ``"directory"``
    Setting reads only GLOBAL there, as a ``"global"`` one does."""
    async with core(declare_with_type, attach=False) as (api, _):
        api.values.set(ONE, 2)
        api.values.set(AT_DIRECTORY, 3)
        api.in_scope(directory(LOCAL)).values.set(AT_DIRECTORY, 4)
        for setting, value in ((ONE, 2), (AT_DIRECTORY, 3)):
            r = api.settings.resolve(setting, MARKDOWN)
            assert (r.value, r.provenance.scope) == (value, GLOBAL), setting.name


@async_test
async def test_set_global_setting_at_directory_raises_naming_declarer() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(ValueError) as raised:
            api.in_scope(directory(LOCAL, "/a")).values.set(ONE, 2)
        assert all(part in str(raised.value) for part in ("t.one", "global", "user"))
        assert api.settings.get(ONE) == 1


@async_test
async def test_set_buffer_setting_at_view_raises() -> None:
    async with core(declare) as (api, _):
        v = view(api)
        with pytest.raises(ValueError):
            api.in_scope(v).values.set(PER_BUFFER, 2)
        assert api.settings.get(PER_BUFFER, v) == 1


@async_test
async def test_set_buffer_setting_at_buffer_type_allowed() -> None:
    async with core(declare) as (api, _):
        b = view(api).buffer
        api.in_scope(b.type).values.set(PER_BUFFER, 4)
        r = api.settings.resolve(PER_BUFFER, b)
        assert (r.value, r.provenance.scope) == (4, b.type.scope)


@async_test
async def test_directory_scope_is_always_open() -> None:
    """A DIRECTORY Scope is open whether or not its Host is configured or
    connected and whether or not the directory exists."""
    nowhere = HostId("t-nowhere")
    async with core(declare, attach=False) as (api, _):
        api.in_scope(directory(nowhere, "/no/such")).values.set(SIZE, 3)
        api.in_scope(directory(nowhere)).values.set(SIZE, 4)
        assert api.settings.get(SIZE, Location(nowhere, PurePosixPath("/no/such/x"))) == 3
        assert api.settings.get(SIZE, Location(nowhere, PurePosixPath("/elsewhere"))) == 4


@async_test
async def test_user_value_at_host_root_beats_buffer_type_value(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.txt"))
        api.in_scope(b.type).values.set(SIZE, 5)
        api.in_scope(directory(LOCAL)).values.set(SIZE, 7)
        r = api.settings.resolve(SIZE, b)
        assert (r.value, r.provenance.scope) == (7, directory(LOCAL))
        assert [s.value for s in r.stack[1:]] == [5]


# --- writing -------------------------------------------------------------------


@async_test
async def test_set_uses_validate_when_given() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(MODE, "b")
        assert api.settings.get(MODE) == "b"
        with pytest.raises(ValueError):
            api.values.set(MODE, "z")
        assert api.settings.get(MODE) == "b"


@async_test
async def test_set_checks_isinstance_without_validate() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.values.set(SIZE, "2")  # type: ignore[arg-type]
        assert api.settings.get(SIZE) == 1


@async_test
async def test_set_undeclared_raises_keyerror() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.values.set(Setting("t.nope", int, 0, "", read_at="global"), 1)


@async_test
async def test_set_at_closed_target_raises() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        at_b = api.in_scope(b)
        api.buffers.close(b)
        with pytest.raises(ValueError):
            at_b.values.set(SIZE, 3)


@async_test
async def test_unset_restores_lower_value() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        api.values.set(SIZE, 2)
        api.in_scope(b).values.set(SIZE, 3)
        api.in_scope(b).values.unset(SIZE)
        assert api.settings.get(SIZE, b) == 2
        api.values.unset(SIZE)
        assert api.settings.get(SIZE, b) == 1


@async_test
async def test_values_removed_when_owner_goes_away() -> None:
    async with core(declare, attach=False) as (api, _):
        c = api.child("c")
        c.values.set(SIZE, 9)
        assert api.settings.get(SIZE) == 9
        c.close()
        assert api.settings.get(SIZE) == 1


@async_test
async def test_values_at_buffer_removed_when_buffer_closes() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        api.in_scope(b).values.set(SIZE, 3)
        api.buffers.close(b)
        assert api.settings.get(SIZE, b) == 1  # reading at a closed Buffer reads its last path


# --- SettingChanged --------------------------------------------------------------


@async_test
async def test_setting_changed_only_when_effective_value_changes() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        api.values.set(SIZE, 2)
        b = api.buffers.create("b")
        api.in_scope(b).values.set(SIZE, 2)  # same effective value there
        changes = [r.event for r in logged(api, SettingChanged) if r.event.setting == SIZE]
        assert len(changes) == 1
        assert changes[0].at == GLOBAL


@async_test
async def test_setting_changed_reaches_buffer_scoped_subscriber() -> None:
    async with core(declare, attach=False) as (api, _):
        b = api.buffers.create("b")
        heard: list[SettingChanged] = []
        api.in_scope(b).subscribe(SettingChanged, lambda r: heard.append(r.event))
        await drained(api, lambda: api.values.set(SIZE, 2))
        assert [e.setting for e in heard] == [SIZE]


# --- declarations ------------------------------------------------------------------


@async_test
async def test_declare_setting_duplicate_raises() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.declare_setting(Setting("t.size", str, "", "Same name.", read_at="global"))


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
            api.declare_setting(Setting("d.x", int, 0, "", read_at="global"))

    async with core(lambda api: api.enable(Declarer), attach=False) as (api, _):
        assert api.settings.find("d.x") is not None
        api.disable(Declarer)
        assert api.settings.find("d.x") is None


# --- Agent Sessions ------------------------------------------------------------------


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
        assert api.settings.get(SIZE) == 2


@async_test
async def test_a_plain_child_owner_can_still_set_values():
    async with core(declare, attach=False) as (api, _):
        c = api.child("helper")
        c.values.set(SIZE, 4)
        assert api.settings.get(SIZE) == 4


# --- user_only, update and Resolved.keys ------------------------------------------------


TABLE: Setting[Mapping[str, int]] = Setting(
    "t.table", Mapping, MappingProxyType({"a": 1, "b": 2}), "A Mapping.", read_at="global"
)
SMALL: Setting[Mapping[str, int]] = Setting(
    "t.small", Mapping, MappingProxyType({"a": 1}), "At most two keys per owner.", read_at="global",
    validate=lambda v: _at_most_two(v), merge=True,
)
MERGED_TABLE: Setting[Mapping[str, int]] = Setting(
    "t.merged-table", Mapping, MappingProxyType({"a": 1, "b": 2}), "A merged Mapping.", read_at="global", merge=True
)
MINE = Setting(
    "t.mine", int, 1, "Only the user's config code sets it.", read_at="view", workspace="always", user_only=True
)
MINE_TABLE: Setting[Mapping[str, int]] = Setting(
    "t.mine-table", Mapping, MappingProxyType({}), "A user_only Mapping.", read_at="global", user_only=True,
    merge=True,
)


def _at_most_two(v: Any) -> Mapping[str, int]:
    if not isinstance(v, Mapping) or len(v) > 2:
        raise ValueError("at most two keys")
    return MappingProxyType(dict(v))


def declare_tables(api: UserApi) -> None:
    for s in (TABLE, SMALL, MERGED_TABLE, MINE, MINE_TABLE):
        api.declare_setting(s)


def with_init(*steps: Callable[[UserApi], Any]) -> Callable[[UserApi], None]:
    """``declare_tables``, then ``steps``, all from ``init.py``."""

    def init(api: UserApi) -> None:
        declare_tables(api)
        for step in steps:
            step(api)

    return init


@async_test
async def test_update_starts_from_empty_not_the_declared_default() -> None:
    async with core(with_init(lambda api: api.values.update(MERGED_TABLE, {"b": 3, "c": 4})), attach=False) as (api, _):
        r = api.settings.resolve(MERGED_TABLE)
        assert dict(r.stack[0].value) == {"b": 3, "c": 4}  # the user's own value
        assert dict(r.value) == {"b": 3, "c": 4, "a": 1}


@async_test
async def test_update_merges_with_this_owners_current_value() -> None:
    steps = (lambda api: api.values.set(MERGED_TABLE, {"x": 1}), lambda api: api.values.update(MERGED_TABLE, {"y": 2}))
    async with core(with_init(*steps), attach=False) as (api, _):
        assert dict(api.settings.resolve(MERGED_TABLE).stack[0].value) == {"x": 1, "y": 2}


@async_test
async def test_update_raises_type_error_for_a_setting_that_does_not_merge() -> None:
    async with core(declare_tables, attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.values.update(TABLE, {"a": 5})
        assert dict(api.settings.get(TABLE)) == {"a": 1, "b": 2}


@async_test
async def test_validate_runs_on_this_owners_own_value_not_the_fold() -> None:
    """SMALL allows two keys per owner: the user's third key is refused,
    though the fold already holds three with the default's ``a``."""
    raised: list[BaseException] = []

    def step(api: UserApi) -> None:
        api.values.update(SMALL, {"b": 2})
        api.values.update(SMALL, {"c": 3})
        try:
            api.values.update(SMALL, {"d": 4})
        except Exception as e:
            raised.append(e)

    async with core(with_init(step), attach=False) as (api, _):
        assert [type(e) for e in raised] == [ValueError]
        r = api.settings.resolve(SMALL)
        assert dict(r.stack[0].value) == {"b": 2, "c": 3}
        assert dict(r.value) == {"b": 2, "c": 3, "a": 1}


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
            api.values.update(MERGED_TABLE, {"a": 1})


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_update_a_setting_value() -> None:
    from kelpye.interfaces.config.settings import ConfigurationRefused

    async with core(declare_tables, attach=False) as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.values.update(MERGED_TABLE, {"a": 5})
        assert dict(api.settings.get(MERGED_TABLE)) == {"a": 1, "b": 2}


@async_test
async def test_resolved_keys_records_where_each_key_was_set() -> None:
    async with core(with_init(lambda api: api.values.update(MERGED_TABLE, {"c": 3})), attach=False) as (api, _):
        keys = api.settings.resolve(MERGED_TABLE).keys
        assert keys is not None and set(keys) == {"a", "b", "c"}
        assert (keys["c"].source, keys["c"].file) == ("user", "init.py")
        assert keys["a"].scope is None and keys["a"].file is None


@async_test
async def test_resolved_keys_of_a_mapping_set_whole_all_name_that_set() -> None:
    async with core(with_init(lambda api: api.values.set(TABLE, {"x": 1, "y": 2})), attach=False) as (api, _):
        r = api.settings.resolve(TABLE)
        assert r.keys is not None and dict(r.keys) == {"x": r.provenance, "y": r.provenance}


@async_test
async def test_resolved_keys_is_none_for_a_value_that_isnt_a_mapping() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(SIZE, 2)
        assert api.settings.resolve(SIZE).keys is None


@async_test
async def test_the_users_config_code_sets_a_user_only_setting() -> None:
    steps = (lambda api: api.values.set(MINE, 2), lambda api: api.values.update(MINE_TABLE, {"k": 1}))
    async with core(with_init(*steps), attach=False) as (api, _):
        r = api.settings.resolve(MINE)
        assert (r.value, r.provenance.file) == (2, "init.py")
        assert dict(api.settings.get(MINE_TABLE)) == {"k": 1}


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
        assert api.settings.get(MINE) == 1 and dict(api.settings.get(MINE_TABLE)) == {}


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
        assert api.settings.get(MINE) == 1


@pytest.mark.security
@async_test
async def test_a_workspace_config_value_for_a_user_only_setting_is_ignored(tmp_path: Path) -> None:
    async with core(declare_tables, attach=False) as (api, _):
        workspace(tmp_path, '"t.mine" = 2\n')
        b = await api.buffers.open(file(tmp_path, "ws/a.txt"))
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        r = api.settings.resolve(MINE, b)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


# --- merged Settings (Setting.merge) -------------------------------------------------

TAGS = Setting("t.tags", frozenset, frozenset({"base"}), "Merged set.", read_at="view", merge=True)
GLOBS = Setting("t.globs", Mapping, MappingProxyType({"*": "outer"}), "Merged table.", read_at="view", merge=True)


def declare_merged(api: UserApi) -> None:
    api.declare_setting(TAGS)
    api.declare_setting(GLOBS)


@pytest.mark.parametrize("default", [0, "x", (), [], None])
def test_a_merged_setting_needs_a_frozenset_or_mapping_default(default: Any) -> None:
    with pytest.raises(ValueError):
        Setting("t.x", object, default, "", read_at="view", merge=True)
    assert Setting("t.x", frozenset, frozenset(), "", read_at="view", merge=True).merge
    assert not Setting("t.x", int, 0, "", read_at="view").merge


@async_test
async def test_a_merged_frozenset_is_the_union_along_the_path_with_each_elements_provenance() -> None:
    async with core(declare_merged) as (api, _):
        v = view(api)
        api.values.set(TAGS, frozenset({"g"}))
        api.in_scope(v.buffer).values.set(TAGS, frozenset({"b"}))
        api.in_scope(v).values.set(TAGS, frozenset({"v", "g"}))
        r = api.settings.resolve(TAGS, v)
        assert r.value == frozenset({"base", "g", "b", "v"})
        assert r.provenance.scope == v.scope[0]
        assert r.keys is not None
        assert r.keys["v"].scope == v.scope[0] and r.keys["b"].scope == v.buffer.scope[0]
        assert r.keys["g"].scope == v.scope[0]  # the innermost value naming it
        assert r.keys["base"].scope is None


@async_test
async def test_a_merged_mapping_lets_inner_keys_win_and_orders_them_first() -> None:
    async with core(declare_merged) as (api, _):
        v = view(api)
        api.values.set(GLOBS, {"*.a": "global", "*.b": "global"})
        api.in_scope(v).values.set(GLOBS, {"*.b": "view"})
        r = api.settings.resolve(GLOBS, v)
        assert list(r.value.items()) == [("*.b", "view"), ("*.a", "global"), ("*", "outer")]
        assert r.keys is not None
        assert r.keys["*.b"].scope == v.scope[0] and r.keys["*.a"].scope == GLOBAL


@async_test
async def test_a_merged_setting_folds_every_owner_so_the_user_removes_a_plugins_element() -> None:
    class Adder(Plugin):
        name: ClassVar[str] = "t-adder"

        def activate(self, api: PluginApi) -> None:
            api.values.set(TAGS, frozenset({"plugin"}))

    def setup(api: UserApi) -> None:
        declare_merged(api)
        api.enable(Adder)
        api.values.set(TAGS, frozenset())  # adds nothing; it clears nothing either

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(TAGS)
        assert r.value == frozenset({"plugin", "base"})
        assert [s.provenance.source for s in r.stack[1:]] == ["t-adder"]
        api.values.remove(TAGS, "plugin")
        assert api.settings.get(TAGS) == frozenset({"base"})
