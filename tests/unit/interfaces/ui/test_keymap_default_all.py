"""``Keymap.set_default(..., keys="all")`` (ui/keymap.py): the default of
a Keymap at a View Type, that takes every key, as a terminal needs to send control,
Meta and named keys to its program.
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Mouse, MouseKind, TextInput
from kelpye.interfaces.ui.keymap import KeyBind, KeyBindGroup, parse_keys
from kelpye.interfaces.ui.view_type import ViewType
from tests.unit.interfaces.harness import async_test, cmd, core, register_types, view
from tests.unit.interfaces.ui.ui_helpers import at_view, client, recorder

TERM = ViewType("t-terminal")
ESCAPE = KeyBindGroup("escape", "terminal")


def _enter(api: UserApi) -> None:
    register_types(api, TERM)
    view(api).enter(TERM)


@async_test
async def test_an_all_default_takes_control_meta_and_named_keys():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        _enter(api)
        await d.press("C-x M-x <f5> RET <up> TAB a")
        assert [r.key and r.key.chord for r in runs] == [parse_keys(k)[0] for k in
                                                       ("C-x", "M-x", "<f5>", "RET", "<up>", "TAB", "a")]


@async_test
async def test_an_all_default_takes_committed_text():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        _enter(api)
        await d.send(TextInput("日本"))
        assert [r.text for r in runs] == ["日本"]


@async_test
async def test_a_text_default_still_takes_only_printable_keys():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"))
        _enter(api)
        await d.press("C-x a")
        assert [r.text for r in runs] == ["a"]
        [info] = api.keys.keymaps(TERM)
        assert info.default_keys == "text"


@async_test
async def test_explicit_bindings_and_mounts_win_over_an_all_default():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        normal = recorder(api, "t-normal")
        km = api.in_scope(TERM).keymap
        km.set_default(cmd("t-input"), keys="all")
        api.in_group(ESCAPE).bind(KeyBind("C-n", cmd("t-normal")))
        km.bind(KeyBind("C-\\", ESCAPE))
        _enter(api)
        await d.press("C-\\ C-n")
        assert (len(normal), runs) == (1, [])
        await d.press("C-\\ x")  # under the prefix, unbound: never the default
        assert runs == []
        await d.press("x")
        assert [r.text for r in runs] == ["x"]


@async_test
async def test_c_g_never_reaches_an_all_default():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        _enter(api)
        await d.press("C-g")
        assert runs == []


@async_test
async def test_mouse_keys_never_reach_an_all_default():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        _enter(api)
        await d.send(Mouse(MouseKind.PRESS, 0, 0, button=1))
        assert runs == []


@async_test
async def test_a_transient_keymap_goes_before_an_all_default():
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        cap = recorder(api, "t-cap")
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        _enter(api)
        client(api).keyboard.transient(KeyBind("C-a", cmd("t-cap")))
        await d.press("C-a")
        assert (len(cap), runs) == (1, [])


@async_test
async def test_an_all_default_shadows_later_layers_but_not_earlier_ones():
    # Layers (KeyResolver.resolve): narrowest Scope first, so TERM comes after VIEW and before GLOBAL.
    async with core() as (api, d):
        runs = recorder(api, "t-input")
        execute = recorder(api, "t-execute")
        view_x = recorder(api, "t-view-x")
        v = view(api)
        api.keymap.bind(KeyBind("M-x", cmd("t-execute")), KeyBind("C-c a", cmd("t-execute")))  # GLOBAL, a later layer
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        at_view(api, v).keymap.bind(KeyBind("C-x", cmd("t-view-x")))  # VIEW, an earlier layer
        _enter(api)
        await d.press("C-x M-x C-c a")
        assert len(view_x) == 1 and execute == [] and [r.key and r.key.chord for r in runs] == [
            parse_keys(k)[0] for k in ("M-x", "C-c", "a")]

        api.in_scope(v.scope & TERM).keymap.set_default(cmd("t-input"), keys="all")  # before VIEW
        await d.press("C-x")
        assert len(view_x) == 1 and runs[-1].key is not None and runs[-1].key.chord == parse_keys("C-x")[0]


@async_test
async def test_describe_hides_what_an_all_default_shadows():
    async with core() as (api, _):
        v = view(api)
        api.keymap.bind(KeyBind("M-x", cmd("t-execute")), KeyBind("C-c a", cmd("t-execute")))
        vk = api.in_scope(v.scope & TERM).keymap
        vk.set_default(cmd("t-input"), keys="all")
        vk.bind(KeyBind("C-\\", ESCAPE))
        api.in_group(ESCAPE).bind(KeyBind("C-n", cmd("t-normal")))
        _enter(api)
        desc = client(api).keyboard.describe()
        assert desc.default is not None and desc.default.command == "t-input"
        assert {c.chord for c in desc.choices} == {parse_keys("C-\\")[0]}
        assert list(api.keys.where_is("t-execute", v)) == []
        assert [c.binding.command for c in api.keys.explain(parse_keys("M-x"), v)] == ["t-input", "t-execute"]


@async_test
async def test_keymap_info_reports_an_all_default():
    async with core() as (api, _):
        api.in_scope(TERM).keymap.set_default(cmd("t-input"), keys="all")
        [info] = api.keys.keymaps(TERM)
        assert (info.default, info.default_keys) == ("t-input", "all")


@pytest.mark.security
@async_test
async def test_only_a_keymap_at_a_view_type_can_take_every_key():
    async with core() as (api, _):
        with pytest.raises(ValueError):
            api.keymap.set_default(cmd("t-input"), keys="all")
        with pytest.raises(ValueError):
            at_view(api, view(api)).keymap.set_default(cmd("t-input"), keys="all")
        assert all(i.default_keys == "text" for i in api.keys.keymaps(GLOBAL))
