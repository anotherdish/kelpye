"""Keyspaces and KeyMounts: a Keyspace's keys are typed through every mount
that reaches it, resolved at key time along the same Scopes and Layers; the
prefix help key lists what follows; Plugins offer keys (``KeyOffer``) that
``bind_keys`` places, reporting conflicts and unreachable Keyspaces."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from kelpye.interfaces.commands import keys_show
from kelpye.interfaces.core_settings import PREFIX_HELP_KEY
from kelpye.interfaces.runtime.plugin import KeyConflict, KeyDefault, KeyOffer, Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.ui.keymap import Bound, KeyBind, KeyMount, Keyspace, KeyState, Prefix, Unbound, parse_keys
from tests.unit.interfaces.harness import async_test, cmd, core, view
from tests.unit.interfaces.ui.ui_helpers import at_view, recorder

FILES = Keyspace("files", "file")
LEADER = Keyspace("lead", "leader")
NORMAL = KeyState("normal")
CODE = BufferType("t-code", "Code", parent=TEXT)


def resolve(api: Any, keys: str, at: object = None, state: KeyState | None = None) -> Any:
    return api.keys.resolve(parse_keys(keys), at if at is not None else view(api), state)


def command(api: Any, keys: str, at: object = None, state: KeyState | None = None) -> str | None:
    got = resolve(api, keys, at, state)
    return got.command if isinstance(got, Bound) else None


# --- values -----------------------------------------------------------------------------------------


def test_a_keyspace_is_its_name() -> None:
    assert Keyspace("files", "file") == Keyspace("files", "other label", "doc")
    for bad in (("", "x"), ("has space", "x"), ("k", "x" * 40)):
        with pytest.raises(ValueError):
            Keyspace(*bad)


def test_a_mount_checks_its_keys() -> None:
    assert KeyMount("SPC f", FILES).keys == parse_keys("SPC f")
    assert KeyMount((), FILES).keys == ()  # an include
    for bad in ("<mouse-1>", "C-g"):
        with pytest.raises(ValueError):
            KeyMount(bad, FILES)


def test_an_offer_checks_its_entries() -> None:
    assert KeyOffer(FILES, KeyBind("f", cmd("find"))).entries == (KeyBind("f", cmd("find")),)
    with pytest.raises(TypeError):
        KeyOffer(FILES, KeyMount("x", LEADER))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        KeyOffer(FILES, KeyBind("f", cmd("a")), state=NORMAL)
    with pytest.raises(ValueError):
        KeyOffer(FILES, KeyDefault(cmd("text-insert")))
    with pytest.raises(ValueError):
        KeyOffer(None, KeyDefault(cmd("t-input"), keys="all"))  # every key, but no Key State
    with pytest.raises(ValueError):
        KeyOffer(None, KeyBind("f", cmd("a")), KeyBind("f", cmd("b")))


# --- resolving through mounts ------------------------------------------------------------------------


@async_test
async def test_a_keyspace_is_typed_through_each_mount() -> None:
    async with core() as (api, _):
        api.keyspace(FILES).bind(KeyBind("f", cmd("find")))
        api.keyspace(LEADER).bind(KeyMount("f", FILES))
        api.keymap.bind(KeyMount("M-SPC", LEADER), KeyMount("C-c f", FILES))
        api.state_keymap(NORMAL).bind(KeyMount("SPC", LEADER))
        assert isinstance(resolve(api, "SPC f", state=NORMAL), Prefix)
        assert command(api, "SPC f f", state=NORMAL) == command(api, "M-SPC f f") == command(api, "C-c f f") == "find"
        assert resolve(api, "SPC f f") == Unbound()  # SPC is mounted only in NORMAL
        got = resolve(api, "SPC f f", state=NORMAL)
        assert [(s.keys, s.keyspace) for s in got.path] == [(parse_keys("SPC"), LEADER), (parse_keys("f"), FILES)]
        assert got.keyspace == FILES


@async_test
async def test_a_keyspace_resolves_along_the_scope_it_is_reached_from() -> None:
    async with core() as (api, _):
        api.keymap.bind(KeyMount("C-c", FILES))
        api.keyspace(FILES).bind(KeyBind("a", cmd("global-a")))
        api.at(CODE).keyspace(FILES).bind(KeyBind("a", cmd("code-a")))
        assert command(api, "C-c a", CODE) == "code-a"
        assert command(api, "C-c a", TEXT) == "global-a"


@async_test
async def test_an_include_adds_a_keyspace_at_the_root() -> None:
    async with core() as (api, _):
        api.keyspace(FILES).bind(KeyBind("K", cmd("hover")))
        api.state_keymap(NORMAL).bind(KeyMount((), FILES))
        assert command(api, "K", state=NORMAL) == "hover"
        assert command(api, "K") is None


@async_test
async def test_a_hide_masks_a_mount_below_it() -> None:
    async with core() as (api, _):
        api.keyspace(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyMount("M-SPC", FILES))
        at_view(api, view(api)).keymap.hide("M-SPC")
        assert resolve(api, "M-SPC f") == Unbound()


@async_test
async def test_an_unbound_key_in_a_keyspace_falls_through() -> None:
    async with core() as (api, _):
        api.keymap.bind(KeyMount((), FILES))
        api.child("later").keymap.bind(KeyBind("x", cmd("later-x")))
        assert command(api, "x") == "later-x"


@async_test
async def test_keyspace_keymaps_have_no_default() -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.keyspace(FILES).set_default(cmd("text-insert"))


@async_test
async def test_describe_and_where_is_cross_mounts() -> None:
    async with core() as (api, _):
        api.keyspace(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyMount("C-c f", FILES), KeyMount("M-f", FILES))
        [choice] = api.keys.describe(parse_keys("C-c"), view(api))
        assert choice.label == "file" and choice.keyspace == FILES and choice.under == 1
        assert set(api.keys.where_is("find", view(api))) == {parse_keys("C-c f f"), parse_keys("M-f f")}


# --- the prefix help key ------------------------------------------------------------------------------


@async_test
async def test_the_prefix_help_key_after_a_prefix_runs_keys_show_for_it() -> None:
    async with core() as (api, d):
        assert d is not None
        api.values.set(PREFIX_HELP_KEY, "<f1>")
        recorder(api, "find")
        api.keyspace(FILES).bind(KeyBind("f", cmd("find")))
        api.keymap.bind(KeyMount("C-c", FILES))
        await d.press("C-c <f1>")
        keys = api.buffers.named("*keys*")
        assert keys is not None and str(keys.text).startswith("Keys after C-c")


@async_test
async def test_a_binding_of_the_prefix_help_key_after_a_prefix_wins() -> None:
    async with core() as (api, d):
        assert d is not None
        api.values.set(PREFIX_HELP_KEY, "<f1>")
        runs = recorder(api, "t-help")
        api.keyspace(FILES).bind(KeyBind("<f1>", cmd("t-help")))
        api.keymap.bind(KeyMount("C-c", FILES))
        await d.press("C-c <f1>")
        assert len(runs) == 1


@async_test
async def test_keys_show_lists_the_keys_under_a_prefix_and_how_each_is_reached() -> None:
    async with core() as (api, _):
        recorder(api, "find")
        api.keyspace(FILES).bind(KeyBind("f", cmd("find")))
        api.keyspace(LEADER).bind(KeyMount("x", FILES))
        api.keymap.bind(KeyMount("C-c", LEADER))
        assert "+file (files Keyspace)" in await api.commands.run(keys_show.with_args(prefix="C-c"), view=view(api))
        listing = await api.commands.run(keys_show.with_args(prefix="C-c x"), view=view(api))
        assert "C-c x f" in listing and "-> FILES" in listing and "<- x in LEAD" in listing


# --- offers and bind_keys ----------------------------------------------------------------------------


def offering(name: str, *offers: KeyOffer) -> type[Plugin]:
    """A Plugin ``name`` registering the command its offers bind."""

    class Offering(Plugin):
        keys: ClassVar[tuple[KeyOffer, ...]] = offers

        def activate(self, api: PluginApi) -> None:
            for c in {e.command.name for o in offers for e in o.entries}:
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
        api.keymap.bind(KeyMount("C-c", FILES))

    async with core(setup) as (api, _):
        assert command(api, "C-c f") == "two"
        assert resolve(api, "C-c f").offered_by == "second"
        [c] = conflicts
        assert (c.keys, c.keyspace, c.kept, c.dropped) == (parse_keys("f"), FILES, "second", "first")
        report = api.core.plugins.report
        assert report is not None and any("first" in m and "second" in m for _, m in report.warnings)


@async_test
async def test_a_key_bound_after_bind_keys_replaces_the_offer_under_every_mount() -> None:
    plugin = offering("first", KeyOffer(FILES, KeyBind("f", cmd("one"))))

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.bind_keys(plugin)
        api.keymap.bind(KeyMount("C-c", FILES), KeyMount("M-f", FILES))
        api.keyspace(FILES).bind(KeyBind("f", cmd("mine")))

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
async def test_a_keyspace_no_mount_reaches_is_reported() -> None:
    plugin = offering("stranded", KeyOffer(FILES, KeyBind("f", cmd("one"))))

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.bind_keys(plugin)

    async with core(setup) as (api, _):
        assert FILES in api.core.keys.unplaced()
        report = api.core.plugins.report
        assert report is not None and any("files Keyspace" in m for _, m in report.warnings)
