"""Key Bind Groups: a group's keys are typed wherever the user's config
places it, resolved at key time along the same Scopes and Layers; only that
config places groups; the prefix help key lists what follows; Plugins offer
keys (``KeyOffer``) that ``bind_keys`` binds, reporting conflicts and groups
placed nowhere."""

from __future__ import annotations

import importlib.metadata
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.commands import keys_show
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.core_settings import PREFIX_HELP_KEY
from kelpye.interfaces.runtime.extension import Extension, Registrar
from kelpye.interfaces.runtime.plugin import KeyConflict, KeyDefault, KeyOffer, Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.ui.keymap import (
    MAX_SEQUENCE,
    Bound,
    KeyBind,
    KeyBindGroup,
    KeyState,
    Prefix,
    Unbound,
    parse_keys,
)
from tests.unit.interfaces.harness import async_test, cmd, core, view
from tests.unit.interfaces.ui.ui_helpers import at_view, client, recorder

FILES = KeyBindGroup("files", "file")
LEADER = KeyBindGroup("lead", "leader")
NORMAL = KeyState("normal")
CODE = BufferType("t-code", "Code", parent=TEXT)


def resolve(api: Any, keys: str, at: object = None, state: KeyState | None = None) -> Any:
    return api.keys.resolve(parse_keys(keys), at if at is not None else view(api), state)


def command(api: Any, keys: str, at: object = None, state: KeyState | None = None) -> str | None:
    got = resolve(api, keys, at, state)
    return got.command if isinstance(got, Bound) else None


# --- values -----------------------------------------------------------------------------------------


def test_a_group_is_its_name() -> None:
    assert KeyBindGroup("files", "file") == KeyBindGroup("files", "other label", "doc")
    for bad in (("", "x"), ("has space", "x"), ("k", "x" * 40)):
        with pytest.raises(ValueError):
            KeyBindGroup(*bad)


def test_a_bind_to_a_group_checks_its_keys() -> None:
    bind = KeyBind("SPC f", FILES)
    assert (bind.keys, bind.target) == (parse_keys("SPC f"), FILES)
    for bad in ("<mouse-1>", "C-g", " ".join("a" * MAX_SEQUENCE), ()):
        with pytest.raises(ValueError):
            KeyBind(bad, FILES)


def test_an_offer_checks_its_entries() -> None:
    assert KeyOffer(FILES, KeyBind("f", cmd("find"))).entries == (KeyBind("f", cmd("find")),)
    with pytest.raises(TypeError):
        KeyOffer(FILES, KeyBind("x", LEADER))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        KeyOffer(FILES, KeyBind("f", cmd("a")), state=NORMAL)
    with pytest.raises(ValueError):
        KeyOffer(FILES, KeyDefault(cmd("text-insert")))
    with pytest.raises(ValueError):
        KeyOffer(None, KeyDefault(cmd("t-input"), keys="all"))  # every key, but no Key State
    with pytest.raises(ValueError):
        KeyOffer(None, KeyBind("f", cmd("a")), KeyBind("f", cmd("b")))


# --- resolving through groups ------------------------------------------------------------------------


@async_test
async def test_a_group_is_typed_wherever_it_is_placed() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.in_group(LEADER).bind(KeyBind("f", FILES))
        api.keymap.bind(KeyBind("M-SPC", LEADER), KeyBind("C-c f", FILES))
        api.in_keystate(NORMAL).bind(KeyBind("SPC", LEADER))
        assert isinstance(resolve(api, "SPC f", state=NORMAL), Prefix)
        assert command(api, "SPC f f", state=NORMAL) == command(api, "M-SPC f f") == command(api, "C-c f f") == "find"
        assert resolve(api, "SPC f f") == Unbound()  # SPC leads there only in NORMAL
        got = resolve(api, "SPC f f", state=NORMAL)
        assert [(s.keys, s.group) for s in got.path] == [(parse_keys("SPC"), LEADER), (parse_keys("f"), FILES)]
        assert got.group == FILES


@async_test
async def test_a_group_resolves_along_the_scope_it_is_reached_from() -> None:
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c", FILES))
        api.in_group(FILES).bind(KeyBind("a", cmd("global-a")))
        api.in_scope(CODE).in_group(FILES).bind(KeyBind("a", cmd("code-a")))
        assert command(api, "C-c a", CODE) == "code-a"
        assert command(api, "C-c a", TEXT) == "global-a"


@async_test
async def test_an_include_adds_a_group_at_the_root() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(KeyBind("K", cmd("hover")))
        api.in_keystate(NORMAL).include(FILES)
        assert command(api, "K", state=NORMAL) == "hover"
        assert command(api, "K") is None


@async_test
async def test_a_hide_masks_a_group_placed_below_it() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("M-SPC", FILES))
        at_view(api, view(api)).keymap.hide("M-SPC")
        assert resolve(api, "M-SPC f") == Unbound()


@async_test
async def test_an_unbound_key_in_a_group_falls_through() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.include(FILES)
        api.keymap.bind(KeyBind("C-c", FILES))
        api.child("later").keymap.bind(KeyBind("x", cmd("later-x")), KeyBind("C-c x", cmd("later-c-x")))
        assert [command(api, k) for k in ("f", "x", "C-c f", "C-c x")] == ["find", "later-x", "find", "later-c-x"]


@async_test
async def test_group_keymaps_have_no_default() -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.in_group(FILES).set_default(cmd("text-insert"))


@async_test
async def test_describe_and_where_is_cross_groups() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("C-c f", FILES), KeyBind("M-f", FILES))
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.group == FILES and choice.under == 1
        assert set(api.keys.where_is("find", view(api))) == {parse_keys("C-c f f"), parse_keys("M-f f")}


# --- nesting ------------------------------------------------------------------------------------------


@async_test
async def test_nesting_binds_into_the_group_not_the_path() -> None:
    async with core() as (api, _):
        api.in_group(LEADER).group("p", FILES).bind(KeyBind("f", cmd("find")))
        api.in_keystate(NORMAL).group("SPC", LEADER)
        api.keymap.bind(KeyBind("C-c", FILES))
        assert command(api, "SPC p f", state=NORMAL) == command(api, "C-c f") == "find"


@async_test
async def test_nesting_keeps_the_scope_but_not_the_key_state() -> None:
    async with core() as (api, _):
        scoped = api.in_scope(CODE)
        nested = scoped.in_keystate(NORMAL).group("x", FILES)
        assert nested is scoped.in_group(FILES)
        nested.bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("C-c", FILES))
        assert command(api, "x f", CODE, NORMAL) == command(api, "C-c f", CODE) == "find"
        assert resolve(api, "x f", CODE) == Unbound()  # x leads there only in NORMAL
        assert command(api, "C-c f", TEXT) is None


@async_test
async def test_an_included_groups_keys_come_after_the_keymaps_own_and_earlier_includes() -> None:
    async with core() as (api, _):
        api.in_group(FILES).bind(*(KeyBind(k, cmd(f"files-{k}")) for k in "abc"))
        api.in_group(LEADER).bind(*(KeyBind(k, cmd(f"lead-{k}")) for k in "ab"))
        for group in (LEADER, FILES, LEADER):  # again: nothing changes
            api.keymap.include(group)
        api.keymap.bind(KeyBind("a", cmd("own-a")))
        assert [command(api, k) for k in "abc"] == ["own-a", "lead-b", "files-c"]
        [info] = [i for i in api.keys.keymaps(GLOBAL) if i.owner == "user" and i.group is None and i.state is None]
        assert info.includes == (LEADER, FILES)


@async_test
async def test_a_group_can_not_include_another() -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.in_group(LEADER).include(FILES)


@async_test
async def test_a_group_can_not_lead_back_to_itself() -> None:
    third = KeyBindGroup("third", "third")
    async with core() as (api, _):
        with pytest.raises(ValueError, match="lead → lead"):
            api.in_group(LEADER).bind(KeyBind("x", LEADER))
        api.in_group(LEADER).bind(KeyBind("f", FILES))
        api.in_group(FILES).bind(KeyBind("t", third))
        with pytest.raises(ValueError, match="third → lead → files → third"):  # at another Scope too
            api.in_scope(CODE).in_group(third).bind(KeyBind("k", cmd("k")), KeyBind("l", LEADER))
        api.keymap.bind(KeyBind("C-c", third))
        assert resolve(api, "C-c k", CODE) == Unbound()  # all or none
        api.in_group(LEADER).unbind("f")
        api.in_group(third).bind(KeyBind("l", LEADER))  # no longer a loop


@async_test
async def test_binding_under_the_keys_of_a_group_says_where_to_bind() -> None:
    async with core() as (api, _):
        api.keymap.bind(KeyBind("C-c", FILES))
        with pytest.raises(ValueError, match="files group"):
            api.keymap.bind(KeyBind("C-c f", cmd("find")))


@async_test
async def test_keys_too_long_to_type_are_not_listed() -> None:
    long = " ".join("a" * (MAX_SEQUENCE - 2))
    async with core() as (api, _):
        recorder(api, "fits")
        recorder(api, "too-long")
        api.keymap.bind(KeyBind(long, FILES))
        api.in_group(FILES).bind(KeyBind("x y", cmd("fits")), KeyBind("x z z", cmd("too-long")))
        at = view(api)
        assert api.keys.where_is("fits", at) == [parse_keys(f"{long} x y")]
        assert not api.keys.where_is("too-long", at)
        [choice] = api.keys.describe(parse_keys(long), at)
        assert choice.under == 1
        assert [c.bound.command for c in api.keys.describe(parse_keys(f"{long} x"), at) if c.bound] == ["fits"]
        assert not api.keys.describe(parse_keys(f"{long} x z"), at)


# --- who places groups --------------------------------------------------------------------------------


def refuses_to_place(registrar: Registrar) -> None:
    """``registrar`` places no group in any way, and still binds commands into one."""
    for place in (lambda: registrar.keymap.bind(KeyBind("C-c a", cmd("ok")), KeyBind("C-c f", FILES)),
                  lambda: registrar.keymap.group("C-c f", FILES),
                  lambda: registrar.keymap.include(FILES),
                  lambda: registrar.in_group(LEADER).bind(KeyBind("f", FILES))):
        with pytest.raises(PermissionError):
            place()
    registrar.in_group(FILES).bind(KeyBind("f", cmd("find")))


@pytest.mark.security
@async_test
async def test_only_the_users_own_keymaps_place_groups() -> None:
    tried: list[str] = []

    class Placing(Extension):
        name: ClassVar[str] = "placing-ext"

        @dataclass(frozen=True)
        class Config:
            pass

        def attach(self, registrar: Registrar, target: Any) -> None:
            refuses_to_place(registrar)
            tried.append("extension")

    class PlacingPlugin(Plugin):
        name = "placing"

        def activate(self, api: PluginApi) -> None:
            refuses_to_place(api)
            refuses_to_place(api.preset("chosen"))
            tried.append("plugin")

    async with core(lambda api: api.enable(PlacingPlugin)) as (api, _):
        api.register_extension(Placing)
        api.attach(Placing, view(api))
        assert tried == ["plugin", "extension"]
        refuses_to_place(api.child("helper"))
        assert resolve(api, "C-c a") == Unbound()  # all or none
        api.keymap.bind(KeyBind("C-c", FILES))
        assert command(api, "C-c f") == "find"  # what they bound into the group


CONSOLE = "from kelpye.interfaces.ui.keymap import KeyBind, KeyBindGroup\nfiles = KeyBindGroup('files', 'file')\n"


@async_test
async def test_the_console_binds_as_the_users_config_until_a_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    # No installed Plugins, so the Reload imports no package again under later tests.
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **_: importlib.metadata.EntryPoints([]))

    def setup(api: UserApi) -> None:
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("M-f", cmd("mine")))

    async with core(setup) as (api, _):
        done = await api.python.evaluate(CONSOLE + "api.keymap.bind(KeyBind('M-f', files))", console=True)
        assert done.status == "ok", done
        assert command(api, "M-f f") == "find"
        done = await api.python.evaluate(CONSOLE + "api.child('helper').keymap.include(files)", console=True)
        assert "PermissionError" in str(done)
        kernel = api.core
        await api.commands.run("config-reload")
        found = kernel.keys.resolve(parse_keys("M-f"), None)
        assert isinstance(found, Bound) and found.command == "mine"


@async_test
async def test_nesting_takes_only_a_group() -> None:
    async with core() as (api, _):
        with pytest.raises(TypeError):
            api.keymap.group("C-c f", cmd("find"))
        assert resolve(api, "C-c f") == Unbound()


@async_test
async def test_a_transient_keymap_takes_no_group() -> None:
    async with core() as (api, _):
        with pytest.raises(TypeError):
            client(api).keyboard.transient(KeyBind("x", FILES))  # type: ignore[arg-type]


# --- the prefix help key ------------------------------------------------------------------------------


@async_test
async def test_the_prefix_help_key_after_a_prefix_runs_keys_show_for_it() -> None:
    async with core() as (api, d):
        assert d is not None
        api.values.set(PREFIX_HELP_KEY, "<f1>")
        recorder(api, "find")
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("C-c", FILES))
        await d.press("C-c <f1>")
        keys = api.buffers.named("*keys*")
        assert keys is not None and str(keys.text).startswith("Keys after C-c")


@async_test
async def test_a_binding_of_the_prefix_help_key_after_a_prefix_wins() -> None:
    async with core() as (api, d):
        assert d is not None
        api.values.set(PREFIX_HELP_KEY, "<f1>")
        runs = recorder(api, "t-help")
        api.in_group(FILES).bind(KeyBind("<f1>", cmd("t-help")))
        api.keymap.bind(KeyBind("C-c", FILES))
        await d.press("C-c <f1>")
        assert len(runs) == 1


@async_test
async def test_keys_show_lists_the_keys_under_a_prefix_and_how_each_is_reached() -> None:
    async with core() as (api, _):
        recorder(api, "find")
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.in_group(LEADER).bind(KeyBind("x", FILES))
        api.keymap.bind(KeyBind("C-c", LEADER))
        assert "+file (files group)" in await api.commands.run(keys_show.with_args(prefix="C-c"), view=view(api))
        listing = await api.commands.run(keys_show.with_args(prefix="C-c x"), view=view(api))
        assert "C-c x f" in listing and "-> FILES" in listing and "<- x in LEAD" in listing


# --- offers and bind_keys ----------------------------------------------------------------------------


def offering(name: str, *offers: KeyOffer) -> type[Plugin]:
    """A Plugin ``name`` registering the command its offers bind."""

    class Offering(Plugin):
        keys: ClassVar[tuple[KeyOffer, ...]] = offers

        def activate(self, api: PluginApi) -> None:
            for c in {e.target.command.name for o in offers for e in o.entries if isinstance(e, KeyBind)}:
                recorder(api, c)

    Offering.name = name  # type: ignore[misc]
    return Offering


@async_test
async def test_bind_keys_lets_the_later_plugin_win_and_reports_it() -> None:
    first = offering("first", KeyOffer(FILES, KeyBind("f", cmd("one"))))
    second = offering("second", KeyOffer(FILES, KeyBind("f", cmd("two"))))
    conflicts: list[KeyConflict] = []

    def setup(api: UserApi) -> None:
        api.enable(first)
        api.enable(second)
        conflicts.extend(api.bind_keys(first, second))
        api.keymap.bind(KeyBind("C-c", FILES))

    async with core(setup) as (api, _):
        assert command(api, "C-c f") == "two"
        assert resolve(api, "C-c f").offered_by == "second"
        [c] = conflicts
        assert (c.keys, c.group, c.kept, c.dropped) == (parse_keys("f"), FILES, "second", "first")
        report = api.core.plugins.report
        assert report is not None and any("first" in m and "second" in m for _, m in report.warnings)


@async_test
async def test_a_key_bound_after_bind_keys_replaces_the_offer_everywhere() -> None:
    plugin = offering("first", KeyOffer(FILES, KeyBind("f", cmd("one"))))

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.bind_keys(plugin)
        api.keymap.bind(KeyBind("C-c", FILES), KeyBind("M-f", FILES))
        api.in_group(FILES).bind(KeyBind("f", cmd("mine")))

    async with core(setup) as (api, _):
        assert command(api, "C-c f") == command(api, "M-f f") == "mine"


@async_test
async def test_bind_keys_refuses_a_plugin_that_is_not_enabled() -> None:
    plugin = offering("lonely", KeyOffer(FILES, KeyBind("f", cmd("one"))))

    def setup(api: UserApi) -> None:
        with pytest.raises(ValueError):
            api.bind_keys(plugin)

    async with core(setup):
        pass


@async_test
async def test_a_group_placed_nowhere_is_reported() -> None:
    plugin = offering("stranded", KeyOffer(FILES, KeyBind("f", cmd("one"))))

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.bind_keys(plugin)

    async with core(setup) as (api, _):
        assert FILES in api.core.keys.unplaced()
        report = api.core.plugins.report
        assert report is not None and any("files group" in m for _, m in report.warnings)


@async_test
async def test_an_offer_does_not_replace_a_group_placed_before_it() -> None:
    plugin = offering("first", KeyOffer(LEADER, KeyBind("f", cmd("one")), KeyBind("g", cmd("two"))))
    conflicts: list[KeyConflict] = []

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.in_group(LEADER).bind(KeyBind("f", FILES))
        conflicts.extend(api.bind_keys(plugin))
        api.in_group(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyBind("C-c", LEADER))

    async with core(setup) as (api, _):
        assert command(api, "C-c f f") == "find" and command(api, "C-c g") == "two"
        assert [(c.keys, c.group, c.kept, c.dropped) for c in conflicts] == [(parse_keys("f"), LEADER, "user", "first")]
