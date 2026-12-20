"""Interface contract for Pickers (kelpye_core_plugins/findandpick/interfaces): the
``keys`` table, what registering and attaching a Picker does, and the
default actions. No bundled Plugin is loaded; a test Plugin registers a
Picker, as any third-party Plugin would.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import ClassVar

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye_core_plugins.findandpick.interfaces import (
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    check_keys,
    entry_row,
    go_to,
    keys_field,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from tests.unit.interfaces.harness import async_test, core, edit, file, view
from kelpye.interfaces.ui.keymap import ANY_STATE, KeyState

INSERT = KeyState("insert")
NORMAL = KeyState("normal")



@dataclass(frozen=True)
class FruitConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "peel"}, ANY_STATE: {"C-o": "default"}})


class FruitPicker(Picker[str]):
    name: ClassVar[str] = "findandpick-fruit"
    short: ClassVar[str] = "fruit"
    description: ClassVar[str] = "Fruit"
    Config: ClassVar[type[PickerConfig]] = FruitConfig

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        for name in ("apple", "pear"):
            yield Entry(name, name)


class FruitPlugin(Plugin):
    name: ClassVar[str] = "fruit"

    def activate(self, api: PluginApi) -> None:
        api.register_extension(FruitPicker)


# --- keys ----------------------------------------------------------------------------


def test_check_keys_freezes_a_valid_table() -> None:
    table = check_keys({ANY_STATE: {"TAB": "mark"}, NORMAL: {"d d": "kill"}})
    assert table == {ANY_STATE: {"TAB": "mark"}, NORMAL: {"d d": "kill"}}
    with pytest.raises(TypeError):
        table[INSERT] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        table[ANY_STATE]["C-x"] = "x"  # type: ignore[index]


@pytest.mark.security
@pytest.mark.parametrize("bad", [
    "TAB=mark",
    {"normal": {"x": "a"}},  # a state by name, not by its KeyState value
    {"*": {"x": "a"}},
    {None: {"x": "a"}},
    {NORMAL: {"C-g": "a"}},
    {NORMAL: {"<NotAKey>": "a"}},
    {NORMAL: {"x": "Bad Action"}},
    {NORMAL: {"x": "a" * 65}},
    {NORMAL: {f"<f{i}>": "a" for i in range(1, 66)}},
    {NORMAL: ["x"]},
])
def test_check_keys_rejects_bad_tables(bad: object) -> None:
    with pytest.raises(ValueError):
        check_keys(bad)


def test_keys_field_gives_a_frozen_default_per_picker() -> None:
    assert FruitConfig().keys == {NORMAL: {"d d": "peel"}, ANY_STATE: {"C-o": "default"}}
    assert PickerConfig().keys == {}


@pytest.mark.security
@async_test
async def test_registering_a_picker_declares_its_keys_setting_read_globally() -> None:
    """Picker Config is read globally, so no directory file sets a Picker's keys."""
    async with core(lambda api: api.enable(FruitPlugin), attach=False) as (api, _):
        setting = api.settings.find("findandpick-fruit.keys")
        assert setting is not None and setting.read_at == "global" and setting.doc
        assert FruitPicker.read_at == "global"
        assert api.extension_types(Picker) == [FruitPicker]


@async_test
async def test_configure_sets_a_pickers_keys_by_class() -> None:
    def setup(api: UserApi) -> None:
        api.enable(FruitPlugin)
        api.configure(FruitPicker, keys={INSERT: {"M-p": "peel"}})

    async with core(setup, attach=False) as (api, _):
        setting = api.settings.find("findandpick-fruit.keys")
        assert setting is not None
        assert api.settings.get(setting) == {INSERT: {"M-p": "peel"}}


@async_test
async def test_attach_binds_keys_as_findandpick_action() -> None:
    async with core(lambda api: api.enable(FruitPlugin)) as (api, _):
        v = view(api)
        attachment = api.attach(FruitPicker, v)
        assert isinstance(attachment.extension, FruitPicker)
        dd = api.keys.resolve(parse_keys("d d"), v, NORMAL)
        assert isinstance(dd, Bound) and (dd.command, dd.args) == ("findandpick--action", (("action", "peel"),))
        assert dd.owner == "fruit/findandpick-fruit"
        for state in (None, INSERT, NORMAL):  # ANY_STATE is every state
            bound = api.keys.resolve(parse_keys("C-o"), v, state)
            assert isinstance(bound, Bound) and bound.args == (("action", "default"),)
        [d] = [c for c in api.keys.describe((), v, NORMAL) if c.chord == parse_keys("d")[0]]
        assert d.label is None and d.under == 1  # bindings carry no labels of their own
        attachment.close()
        assert api.keys.resolve(parse_keys("C-o"), v, None) != bound


# --- values and defaults ---------------------------------------------------------------


def test_entry_row_is_one_based() -> None:
    loc = Location(LOCAL, PurePosixPath("/w/a.py"))
    row = entry_row(Entry("a.py:3:5: x", 1, location=loc, line=2, col=4, positions=(0, 1)))
    assert row == {"label": "a.py:3:5: x", "detail": "", "path": "/w/a.py", "line": 3, "col": 5, "positions": [0, 1]}
    assert entry_row(Entry("cmd", "cmd"), positions=(2,)) == {
        "label": "cmd", "detail": "", "path": None, "line": None, "col": None, "positions": [2]}


@async_test
async def test_default_preview_and_actions_open_the_location(tmp_path: Path) -> None:
    loc = file(tmp_path, "a.txt", "zero\none two\n")
    async with core(lambda api: api.enable(FruitPlugin)) as (api, _):
        v = view(api)
        ctx = FindContext(api, v, await api.host(LOCAL), PurePosixPath(tmp_path))
        picker = FruitPicker(FruitConfig())
        entry = Entry("a.txt", "a", location=loc, line=1, col=4)
        assert picker.preview(entry, ctx) == Preview(location=loc, line=1)
        assert picker.preview(Entry("x", "x"), ctx) is None
        assert await picker.act("default", [entry], ctx) is False
        assert v.buffer.location == loc and v.selections.main.head == Position(1, 4)
        with pytest.raises(ValueError):
            await picker.act("peel", [entry], ctx)
        with pytest.raises(ValueError):
            await picker.act("default", [Entry("x", "x")], ctx)


@async_test
async def test_go_to_clamps_into_the_text() -> None:
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, Position(0, 0), "ab\ncd")
        go_to(v, 9, 9)
        assert v.selections.main.head == Position(1, 2)


@pytest.mark.parametrize("short", ["resume", "Bad", "-x"])
def test_a_picker_short_name_is_checked(short: str) -> None:
    with pytest.raises(ValueError, match="short"):
        type("BadPicker", (FruitPicker,), {"short": short})
