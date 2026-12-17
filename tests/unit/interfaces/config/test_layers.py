"""Interface contract for configuration Layers (config/scope.py ``Layer``):
how Setting values and Keymaps written by different owners stack, for
Settings (config/settings.py), Keymaps (ui/keymap.py), presets, System Init
and ``enable`` options (runtime/plugin.py).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, ScopeKind
from kelpye.interfaces.config.settings import ConfigurationRefused, Setting
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, COMMANDS_DISABLED
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.keymap import Bound, Hidden, KeyBind, KeyState, Prefix, Unbound, parse_keys
from tests.unit.interfaces.harness import async_test, core, file, view, workspace


NORMAL = KeyState("normal")

SIZE = Setting("t.size", int, 1, "A plain Setting.", read_at="view")
TABLE: Setting[Mapping[str, int]] = Setting(
    "t.table", Mapping, MappingProxyType({"d": 0}), "A merged Mapping.", read_at="view", merge=True
)
TAGS = Setting("t.tags", frozenset, frozenset({"base"}), "A merged frozenset.", read_at="view", merge=True)
PLAIN: Setting[Mapping[str, int]] = Setting(
    "t.plain", Mapping, MappingProxyType({"d": 0}), "A Mapping that doesn't merge.", read_at="global"
)


def declare(api: UserApi) -> None:
    for s in (SIZE, TABLE, TAGS, PLAIN):
        api.declare_setting(s)


def plugin(plugin_name: str, activate: Callable[[PluginApi], Any] = lambda api: None) -> type[Plugin]:
    """A Plugin that runs ``activate`` and keeps its api in ``apis``, so a
    test can write as it after other Plugins are enabled."""

    class P(Plugin):
        name: ClassVar[str] = plugin_name
        apis: ClassVar[list[PluginApi]] = []

        def activate(self, api: PluginApi) -> None:
            P.apis.append(api)
            activate(api)

    return P


def init(*steps: Callable[[UserApi], Any]) -> Callable[[UserApi], None]:
    """``declare``, then ``steps``, all from ``init.py``."""

    def setup(api: UserApi) -> None:
        declare(api)
        for step in steps:
            step(api)

    return setup


def resolve_keys(api: UserApi, spec: str, at: Any = None, state: KeyState | None = None) -> Any:
    return api.keys.resolve(parse_keys(spec), at, state)


# --- Provenance.layer and line --------------------------------------------------------------


@async_test
async def test_provenance_names_the_layer_of_each_value_in_the_stack(tmp_path: Path) -> None:
    p = plugin("p", lambda api: api.values.set(SIZE, 2))

    async with core(init(lambda api: api.enable(p)), attach=False) as (api, _):
        assert api.settings.resolve(SIZE).provenance.layer == "plugin"
        assert api.settings.resolve(TAGS).provenance.layer == "default"
        api.child("c").values.set(SIZE, 3)  # the user's child: still "plugin"
        api.values.set(SIZE, 4)
        r = api.settings.resolve(SIZE)
        assert [(e.provenance.source, e.provenance.layer) for e in r.stack] == [
            ("user", "user"), ("user:c", "plugin"), ("p", "plugin")]
        workspace(tmp_path, '"t.size" = 5\n')
        b = await api.buffers.open(file(tmp_path, "ws/a.txt"))
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        assert api.settings.resolve(SIZE, b).provenance.layer == "workspace"


@async_test
async def test_provenance_records_the_line_of_the_users_config_code_that_set_it() -> None:
    lines: list[int] = []

    def setup(api: UserApi) -> None:
        declare(api)
        frame = inspect.currentframe()
        assert frame is not None
        lines.append(frame.f_lineno + 1)
        api.values.set(SIZE, 2)
        lines.append(frame.f_lineno + 1)
        api.keymap.bind(KeyBind("C-c o", "t-cmd"))

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert (r.provenance.file, r.provenance.line) == ("init.py", lines[0])
        bound = resolve_keys(api, "C-c o")
        assert isinstance(bound, Bound) and (bound.file, bound.line, bound.layer) == ("init.py", lines[1], "user")
        api.child("c").values.set(SIZE, 3)
        assert api.settings.resolve(SIZE).stack[1].provenance.line is None  # not config code


# --- Setting precedence ---------------------------------------------------------------------


@async_test
async def test_a_narrower_scope_beats_a_higher_layer() -> None:
    p = plugin("p")

    async with core(init(lambda api: api.values.set(SIZE, 2), lambda api: api.enable(p))) as (api, _):
        v = view(api)
        p.apis[0].at(v.buffer).values.set(SIZE, 3)
        assert api.settings.get(SIZE) == 2
        assert api.settings.get(SIZE, v) == 3


@async_test
async def test_layers_order_values_within_one_scope_whatever_the_write_order() -> None:
    """A preset (``configured``) beats its Plugin's own value (``plugin``)
    and loses to ``init.py`` (``user``), though ``init.py`` wrote first."""

    def activate(api: PluginApi) -> None:
        api.preset("dark").values.set(SIZE, 8)
        api.values.set(SIZE, 7)

    p = plugin("p", activate)
    async with core(init(lambda api: api.values.set(SIZE, 5), lambda api: api.enable(p)), attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert [(e.value, e.provenance.source, e.provenance.layer) for e in r.stack] == [
            (5, "user", "user"), (8, "p:dark", "configured"), (7, "p", "plugin")]
        api.values.unset(SIZE)
        assert api.settings.get(SIZE) == 8


@async_test
async def test_within_a_layer_the_later_enabled_plugin_wins_whoever_wrote_last() -> None:
    first, second = plugin("first", lambda api: api.values.set(SIZE, 2)), plugin("second", lambda api: api.values.set(SIZE, 3))

    async with core(init(lambda api: api.enable(first), lambda api: api.enable(second)), attach=False) as (api, _):
        first.apis[0].values.set(SIZE, 4)  # written after second's value
        r = api.settings.resolve(SIZE)
        assert (r.value, r.provenance.source) == (3, "second")
        assert [(s.value, s.provenance.source) for s in r.stack[1:]] == [(4, "first")]


@async_test
async def test_within_a_plugin_children_rank_before_it_and_the_newest_child_first() -> None:
    def activate(api: PluginApi) -> None:
        api.child("older").values.set(SIZE, 2)
        api.child("newer").values.set(SIZE, 3)
        api.values.set(SIZE, 4)  # the Plugin's own value, written last

    async with core(init(lambda api: api.enable(plugin("p", activate))), attach=False) as (api, _):
        r = api.settings.resolve(SIZE)
        assert [e.provenance.source for e in r.stack] == ["p:newer", "p:older", "p"]


# --- merge Settings ---------------------------------------------------------------------------


@async_test
async def test_a_merged_mapping_folds_every_layer_key_by_key_top_entries_winning() -> None:
    p = plugin("p", lambda api: api.values.set(TABLE, {"p": 1, "x": 1}))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.set(TABLE, {"u": 2, "x": 2})),
                    attach=False) as (api, _):
        r = api.settings.resolve(TABLE)
        assert list(r.value.items()) == [("u", 2), ("x", 2), ("p", 1), ("d", 0)]
        assert r.keys is not None
        assert [(r.keys[k].source, r.keys[k].layer) for k in ("u", "x", "p", "d")] == [
            ("user", "user"), ("user", "user"), ("p", "plugin"), ("user", "default")]
        assert (r.provenance.source, [s.provenance.source for s in r.stack[1:]]) == ("user", ["p"])
        assert r.stack[1].value == {"p": 1, "x": 1}  # each entry is what its owner wrote


@async_test
async def test_a_merged_frozenset_folds_every_layer_and_scope() -> None:
    p = plugin("p", lambda api: api.values.set(TAGS, frozenset({"plugin"})))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.set(TAGS, frozenset({"user"})))) as (api, _):
        v = view(api)
        api.at(v).values.set(TAGS, frozenset({"view"}))
        r = api.settings.resolve(TAGS, v)
        assert r.value == frozenset({"view", "user", "plugin", "base"})
        assert r.keys is not None and r.keys["plugin"].source == "p" and r.keys["view"].scope == v.scope[0]


@async_test
async def test_update_starts_from_this_owners_value_never_the_default() -> None:
    """The user's ``update`` adds only its own keys, so it doesn't copy the
    declared default's ``d`` over the Plugin's ``d``."""
    p = plugin("p", lambda api: api.values.set(TABLE, {"d": 1}))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.update(TABLE, {"u": 2})),
                    attach=False) as (api, _):
        r = api.settings.resolve(TABLE)
        assert dict(r.value) == {"u": 2, "d": 1}
        assert r.keys is not None and r.keys["d"].source == "p"


@async_test
async def test_remove_hides_keys_from_every_entry_below_the_default_included() -> None:
    p = plugin("p", lambda api: api.values.set(TABLE, {"p": 1, "q": 1}))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.remove(TABLE, "p", "d")),
                    attach=False) as (api, _):
        r = api.settings.resolve(TABLE)
        assert dict(r.value) == {"q": 1}
        assert r.removed is not None and {k: (pr.source, pr.layer) for k, pr in r.removed.items()} == {
            "p": ("user", "user"), "d": ("user", "user")}


@async_test
async def test_remove_hides_frozenset_elements_and_unset_drops_the_tombstones() -> None:
    p = plugin("p", lambda api: api.values.set(TAGS, frozenset({"plugin"})))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.remove(TAGS, "plugin", "base")),
                    attach=False) as (api, _):
        assert api.settings.get(TAGS) == frozenset()
        api.values.unset(TAGS)
        assert api.settings.get(TAGS) == frozenset({"plugin", "base"})


@async_test
async def test_a_tombstone_hides_only_what_is_below_it() -> None:
    p = plugin("p")

    async with core(init(lambda api: api.values.remove(TABLE, "d"), lambda api: api.enable(p))) as (api, _):
        v = view(api)
        p.apis[0].at(v.buffer).values.set(TABLE, {"d": 5})
        assert "d" not in api.settings.get(TABLE)
        assert api.settings.get(TABLE, v)["d"] == 5  # a narrower Scope is above the tombstone


@async_test
async def test_update_and_set_drop_this_owners_tombstones() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.remove(TABLE, "d", "e")
        api.values.update(TABLE, {"d": 7})
        assert dict(api.settings.get(TABLE)) == {"d": 7}
        api.values.remove(TABLE, "d")
        api.values.set(TABLE, {"x": 1})
        assert dict(api.settings.get(TABLE)) == {"x": 1, "d": 0}


@async_test
async def test_remove_on_a_setting_that_does_not_merge_raises_type_error() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.values.remove(PLAIN, "d")


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_remove() -> None:
    async with core(declare, attach=False) as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.values.remove(TABLE, "d")
        assert dict(api.settings.get(TABLE)) == {"d": 0}


@pytest.mark.security
@async_test
async def test_a_trusted_workspace_cannot_re_enable_a_command_the_user_disabled(tmp_path: Path) -> None:
    """Config files only add to a merged Setting: an empty list, or any
    other value, from a trusted Workspace leaves the user's disable."""
    workspace(tmp_path, '"commands.disabled" = []\n')

    async with core(lambda api: api.values.set(COMMANDS_DISABLED, frozenset({"t-mark"})), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "ws/a.txt"))
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        r = api.settings.resolve(COMMANDS_DISABLED, b)
        assert [e.provenance.scope.kind for e in r.stack if e.provenance.scope] == [ScopeKind.DIRECTORY, ScopeKind.GLOBAL]
        assert "t-mark" in r.value


# --- clear ---------------------------------------------------------------------------------------


@async_test
async def test_clear_hides_everything_below_and_later_writes_add_on_top() -> None:
    p = plugin("p", lambda api: api.values.set(TABLE, {"p": 1}))

    async with core(init(lambda api: api.enable(p), lambda api: api.values.update(TABLE, {"u": 1}),
                         lambda api: api.values.clear(TABLE)), attach=False) as (api, _):
        assert dict(api.settings.get(TABLE)) == {}  # the Plugin's, the default's and the user's own
        api.values.update(TABLE, {"x": 2})
        api.values.set(TABLE, {"y": 3})  # replaces the user's keys; the clear stays
        r = api.settings.resolve(TABLE)
        assert dict(r.value) == {"y": 3}
        assert r.cleared is not None and (r.cleared.source, r.cleared.layer) == ("user", "user")
        assert r.stack[0].cleared is not None and r.stack[1].cleared is None
        api.values.unset(TABLE)
        assert dict(api.settings.get(TABLE)) == {"p": 1, "d": 0}


@async_test
async def test_clear_hides_frozenset_elements_and_leaves_entries_above_it() -> None:
    p = plugin("p")

    async with core(init(lambda api: api.enable(p), lambda api: api.values.clear(TAGS))) as (api, _):
        v = view(api)
        p.apis[0].at(v.buffer).values.set(TAGS, frozenset({"buffer"}))
        assert api.settings.get(TAGS) == frozenset()
        assert api.settings.get(TAGS, v) == frozenset({"buffer"})  # a narrower Scope is above the clear


@async_test
async def test_clear_on_a_setting_that_does_not_merge_raises_type_error() -> None:
    async with core(declare, attach=False) as (api, _):
        with pytest.raises(TypeError):
            api.values.clear(PLAIN)


@pytest.mark.security
@async_test
async def test_clear_then_a_star_deny_locks_agents_out_of_what_system_init_allows_exactly() -> None:
    """``{"*": "deny"}`` alone loses to System Init's exact ``t-mark`` allow;
    after ``clear`` it decides every Permission."""

    def lock_down(api: UserApi) -> None:
        api.system_init()
        api.values.clear(AGENT_PERMISSIONS)
        api.values.update(AGENT_PERMISSIONS, {"*": "deny"})

    async with core(lock_down, attach=False, system_init=system_rules) as (api, _):
        d = api.agent_permissions.decide("t-mark")
        assert (d.policy, d.key) == ("deny", "*")


@pytest.mark.security
@async_test
async def test_a_star_deny_alone_does_not_beat_an_exact_allow_below_it() -> None:
    def setup(api: UserApi) -> None:
        api.system_init()
        api.values.update(AGENT_PERMISSIONS, {"*": "deny"})

    async with core(setup, attach=False, system_init=system_rules) as (api, _):
        assert api.agent_permissions.decide("t-mark").policy == "allow"


# --- presets ------------------------------------------------------------------------------------


@async_test
async def test_a_preset_is_a_child_whose_values_and_keymaps_are_configured() -> None:
    def activate(api: PluginApi) -> None:
        api.keymap.bind(KeyBind("C-c o", "t-plug"))
        dark = api.preset("dark")
        dark.keymap.bind(KeyBind("C-c o", "t-dark"))
        with pytest.raises(ValueError):
            api.preset("dark")  # in use, as for ``child``
        dark.child("sub").values.set(SIZE, 2)  # a preset's children stay configured

    async with core(init(lambda api: api.enable(plugin("p", activate))), attach=False) as (api, _):
        bound = resolve_keys(api, "C-c o")
        assert isinstance(bound, Bound) and (bound.command, bound.owner, bound.layer) == ("t-dark", "p:dark", "configured")
        assert api.settings.resolve(SIZE).provenance.layer == "configured"


# --- System Init and enable options ------------------------------------------------------------------


def system_rules(api: UserApi) -> None:
    """A test's System Init (``core(system_init=...)``): agent rules and a
    state binding."""
    api.values.update(AGENT_PERMISSIONS, {"t-mark": "allow", "t-other": "allow"})
    api.state_keymap(NORMAL).bind(KeyBind("SPC f F", "t-system"))


@async_test
async def test_system_init_writes_as_system_in_the_configured_layer_and_loses_to_init_py() -> None:
    def setup(api: UserApi) -> None:
        api.values.update(AGENT_PERMISSIONS, {"t-mark": "deny"})  # before the call
        api.state_keymap(NORMAL).bind(KeyBind("SPC f F", "t-user"))
        api.system_init()

    async with core(setup, attach=False, system_init=system_rules) as (api, _):
        r = api.settings.resolve(AGENT_PERMISSIONS)
        assert r.value["t-mark"] == "deny"
        assert r.keys is not None
        system = r.keys["t-other"]  # user_only, yet System Init sets it
        assert (system.source, system.layer, system.file) == ("system", "configured", "system-init.py")
        bound = resolve_keys(api, "SPC f F", None, NORMAL)
        assert isinstance(bound, Bound) and bound.command == "t-user"
        shadowed = [b for b in api.keys.bindings(parse_keys("SPC f F"), None, NORMAL) if isinstance(b, Bound)][1]
        assert (shadowed.command, shadowed.owner, shadowed.layer) == ("t-system", "system", "configured")


@async_test
async def test_system_ranks_below_the_plugins_it_enables_so_their_presets_beat_it() -> None:
    """``system`` ranks as if enabled at the start of its ``system_init``
    call: within ``configured``, the preset of a Plugin it enables beats
    what ``system`` writes, even written after the enable."""
    theme = plugin("theme", lambda api: api.preset("dark").values.set(SIZE, 8))

    def system(api: UserApi) -> None:
        api.enable(theme)
        api.values.set(SIZE, 5)

    async with core(init(lambda api: api.system_init()), attach=False, system_init=system) as (api, _):
        r = api.settings.resolve(SIZE)
        assert [(e.value, e.provenance.source, e.provenance.layer) for e in r.stack] == [
            (8, "theme:dark", "configured"), (5, "system", "configured")]


@async_test
async def test_enable_options_are_written_in_the_callers_layer() -> None:
    x = Setting("p.x", int, 0, "", read_at="global")
    y = Setting("q.y", int, 0, "", read_at="global")
    p = plugin("p", lambda api: api.declare_setting(x))
    q = plugin("q", lambda api: api.declare_setting(y))

    def setup(api: UserApi) -> None:
        api.system_init()
        api.enable(p, x=3)

    async with core(setup, attach=False, system_init=lambda api: api.enable(q, y=4)) as (api, _):
        r = api.settings.resolve(x)
        assert (r.value, r.provenance.source, r.provenance.layer) == (3, "user", "user")
        r = api.settings.resolve(y)
        assert (r.value, r.provenance.source, r.provenance.layer, r.provenance.file) == (
            4, "system", "configured", "system-init.py")


@async_test
async def test_enable_options_beat_what_the_plugin_writes_even_later() -> None:
    x = Setting("p.x", int, 0, "", read_at="global")

    def activate(api: PluginApi) -> None:
        api.declare_setting(x)
        api.values.set(x, 1)

    p = plugin("p", activate)
    async with core(lambda api: api.enable(p, x=3), attach=False) as (api, _):
        p.apis[0].values.set(x, 2)
        assert api.settings.get(x) == 3


@async_test
async def test_system_is_a_reserved_plugin_name() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.enable(plugin("system"))


# --- Keymaps -------------------------------------------------------------------------------------


@async_test
async def test_a_narrower_scope_beats_a_higher_layer_for_keys() -> None:
    p = plugin("p")

    async with core(lambda api: (api.keymap.bind(KeyBind("C-c o", "t-user")), api.enable(p))) as (api, _):
        v = view(api)
        p.apis[0].at(v.buffer).keymap.bind(KeyBind("C-c o", "t-plug"))
        bound = resolve_keys(api, "C-c o", v)
        assert isinstance(bound, Bound) and bound.command == "t-plug"


@async_test
async def test_a_higher_layers_stateless_binding_beats_a_lower_layers_state_keymap() -> None:
    def activate(api: PluginApi) -> None:
        api.state_keymap(NORMAL).bind(KeyBind("x", "t-plug-normal"))
        api.state_keymap(NORMAL).set_default("t-plug-all", keys="all")

    async with core(lambda api: (api.enable(plugin("p", activate)), api.keymap.bind(KeyBind("C-c o", "t-user")),
                                 api.keymap.bind(KeyBind("x", "t-user-x")))) as (api, _):
        v = view(api)
        assert [b.command for b in (resolve_keys(api, k, v, NORMAL) for k in ("x", "C-c o"))] == ["t-user-x", "t-user"]
        bound = resolve_keys(api, "y", v, NORMAL)
        assert isinstance(bound, Bound) and (bound.command, bound.via, bound.layer) == ("t-plug-all", "default", "plugin")


@async_test
async def test_bound_layer_is_the_keymap_owners_layer() -> None:
    p = plugin("p", lambda api: api.keymap.bind(KeyBind("C-c p", "t-plug")))

    async with core(lambda api: (api.enable(p), api.keymap.bind(KeyBind("C-c u", "t-user")),
                                 api.child("c").keymap.bind(KeyBind("C-c c", "t-child")))) as (api, _):
        found = [resolve_keys(api, k) for k in ("C-c u", "C-c c", "C-c p")]
        assert [(b.command, b.layer) for b in found] == [("t-user", "user"), ("t-child", "plugin"), ("t-plug", "plugin")]


# --- Keymap.hide --------------------------------------------------------------------------------


def _binds(api: PluginApi) -> None:
    api.keymap.bind(KeyBind("C-c o", "t-plug"), KeyBind("C-c p q", "t-plug-pq"))
    api.keymap.set_default("t-insert")


@async_test
async def test_hide_makes_other_owners_bindings_prefixes_and_defaults_unbound() -> None:
    async with core(lambda api: api.enable(plugin("p", _binds))) as (api, _):
        api.keymap.hide("C-c o", "C-c p", "a")
        assert resolve_keys(api, "C-c o") == Unbound()
        assert resolve_keys(api, "C-c p") == Unbound() and resolve_keys(api, "C-c p q") == Unbound()
        assert resolve_keys(api, "a") == Unbound()  # the Plugin's default doesn't take it
        assert resolve_keys(api, "b") == Bound("t-insert", owner="p", scope=GLOBAL, via="default", layer="plugin")
        [info] = [i for i in api.keys.keymaps(GLOBAL) if i.owner == "user"]
        assert {h.keys for h in info.hidden} == {parse_keys("C-c o"), parse_keys("C-c p"), parse_keys("a")}
        assert {(h.owner, h.scope, h.layer) for h in info.hidden} == {("user", GLOBAL, "user")}


@async_test
async def test_hide_hides_system_init_bindings() -> None:
    async with core(lambda api: (api.system_init(), api.keymap.hide("SPC f F")), attach=False,
                    system_init=system_rules) as (api, _):
        assert resolve_keys(api, "SPC f F", None, NORMAL) == Unbound()
        assert resolve_keys(api, "SPC f", None, NORMAL) == Prefix()


@async_test
async def test_hide_hides_only_what_is_below_it() -> None:
    p = plugin("p")

    async with core(lambda api: (api.enable(p), api.keymap.hide("C-c o"))) as (api, _):
        v = view(api)
        p.apis[0].at(v.buffer).keymap.bind(KeyBind("C-c o", "t-plug"))
        bound = resolve_keys(api, "C-c o", v)
        assert isinstance(bound, Bound) and bound.command == "t-plug"  # a narrower Scope is above the tombstone
        assert resolve_keys(api, "C-c o") == Unbound()


@async_test
async def test_bind_replaces_a_tombstone_and_unbind_removes_it() -> None:
    async with core(lambda api: api.enable(plugin("p", _binds))) as (api, _):
        api.keymap.hide("C-c o")
        api.keymap.bind(KeyBind("C-c o", "t-user"))
        assert resolve_keys(api, "C-c o").command == "t-user"
        api.keymap.hide("C-c o")
        api.keymap.unbind("C-c o")
        assert resolve_keys(api, "C-c o").command == "t-plug"


@async_test
async def test_hide_refuses_what_bind_refuses_in_its_own_keymap() -> None:
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c o", "t-user"))
        for keys in ("C-c", "C-c o x"):
            with pytest.raises(ValueError):
                api.keymap.hide("C-c z", keys)  # all or none
        assert resolve_keys(api, "C-c z") == Unbound() and resolve_keys(api, "C-c o").command == "t-user"
        assert not [i.hidden for i in api.keys.keymaps(GLOBAL) if i.hidden]


@async_test
async def test_bindings_lists_a_tombstone_before_what_it_hides() -> None:
    async with core(lambda api: (api.enable(plugin("p", _binds)), api.keymap.hide("C-c p"))) as (api, _):
        found = api.keys.bindings(parse_keys("C-c p q"), view(api))
        assert len(found) == 2
        hidden, bound = found
        assert isinstance(hidden, Hidden) and (hidden.keys, hidden.owner, hidden.scope, hidden.layer) == (
            parse_keys("C-c p"), "user", GLOBAL, "user")
        assert isinstance(bound, Bound) and (bound.command, bound.layer) == ("t-plug-pq", "plugin")


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_hide_keys() -> None:
    async with core(lambda api: api.enable(plugin("p", _binds))) as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.keymap.hide("C-c o")
        assert resolve_keys(api, "C-c o").command == "t-plug"
