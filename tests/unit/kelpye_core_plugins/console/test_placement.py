"""``ConsolePlacement``: Consoles share the main area with files. The default
terminal's own cases are in ``terminal/interfaces/test_terminal.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.core_settings import DEDICATED
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import CONSOLE, BufferType
from kelpye.interfaces.ui.console import end_of
from kelpye.interfaces.ui.view import Layout, Region, View
from kelpye_core_plugins import ConsolePlugin
from kelpye_core_plugins.console.interfaces import ConsolePlacement
from kelpye_core_plugins.repl.interfaces.commands import repl
from tests import own_init
from tests.unit.interfaces.harness import async_test, core, isolate_state
from tests.unit.interfaces.runtime.test_plugin import plugin
from tests.unit.interfaces.ui.ui_helpers import client, until

KIND = BufferType("t-kind", "Kind", parent=CONSOLE)


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


class Consoles:
    """Buffers ``a``, ``b`` and ``c`` of a Console type, made by a Plugin."""

    def __init__(self) -> None:
        self.made: dict[str, Buffer] = {}

    def __call__(self, api: UserApi) -> None:
        def activate(owner: PluginApi) -> None:
            owner.register_buffer_type(KIND)
            for name in "abc":
                self.made[name] = owner.buffers.create(f"*{name}*", type=KIND, text="line\n" * 99, read_only=True)

        api.enable(ConsolePlugin)
        api.enable(plugin("t-consoles", activate))


def show(api: PluginApi, b: Buffer) -> View:
    return api.service(ConsolePlacement).show(client(api).layout, b)


def regions(layout: Layout, b: Buffer) -> list[Region | None]:
    return [layout.region_of(v) for v in layout.views() if v.buffer is b]


def blank(api: PluginApi) -> View:
    v = client(api).view
    v.show(api.buffers.create("t-blank"))
    return v


@async_test
async def test_the_newest_takes_main_and_only_it_gives_way_to_text() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, blank(api)
        a, b = made.made["a"], made.made["b"]
        assert show(api, a) is main and show(api, b) is main
        assert regions(layout, a) == [] and api.buffers.get(a.id) is a
        main.show(api.buffers.create("t-text", text="t"))  # before any callback saw a or b
        await until(lambda: regions(layout, b) == [Region.BOTTOM])
        assert regions(layout, a) == [] and layout.active is main


@async_test
async def test_one_docked_by_replacement_shows_its_end() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main, a = client(api).layout, blank(api), made.made["a"]
        show(api, a)
        main.show(api.buffers.create("t-text", text="t"))
        await until(lambda: regions(layout, a) == [Region.BOTTOM])
        [v] = [v for v in layout.views() if v.buffer is a]
        assert v.selections.main.head == end_of(a.text) and v.top_line > 0


@async_test
async def test_one_replaced_by_two_texts_at_once_is_docked() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main, a = client(api).layout, blank(api), made.made["a"]
        show(api, a)
        for name in ("t-one", "t-two"):
            main.show(api.buffers.create(name, text="t"))
        await until(lambda: regions(layout, a) == [Region.BOTTOM])


@async_test
async def test_docked_beside_text_they_share_the_dock() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, blank(api)
        main.show(api.buffers.create("t-text", text="t"))
        for name in "ab":
            show(api, made.made[name])
            assert regions(layout, made.made[name]) == [Region.BOTTOM]
        assert regions(layout, made.made["a"]) == [Region.BOTTOM]


@async_test
async def test_both_in_main_by_a_split_both_give_way() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, blank(api)
        a, b = made.made["a"], made.made["b"]
        show(api, b)
        show(api, a)
        layout.open(b, beside=main)
        layout.open(api.buffers.create("t-text", text="t"), beside=main)
        await until(lambda: regions(layout, a) == regions(layout, b) == [Region.BOTTOM])


@async_test
async def test_a_docked_one_takes_main_from_another_once_no_text_shows() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, client(api).view
        a, b = made.made["a"], made.made["b"]
        main.show(api.buffers.create("t-text", text="t"))
        show(api, a)
        main.show(api.buffers.create("t-blank"))
        show(api, b)
        assert regions(layout, a) == [Region.BOTTOM] and regions(layout, b) == [Region.MAIN]
        show(api, a)
        assert regions(layout, a) == [Region.MAIN] and regions(layout, b) == []


@async_test
async def test_a_closed_one_isnt_reopened_and_others_arent_moved() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, blank(api)
        a, c = made.made["a"], made.made["c"]
        text = api.buffers.create("t-text", text="t")
        show(api, a)
        layout.open(c, beside=main)  # never passed to show
        api.buffers.close(a)
        layout.open(text, beside=main)
        await until(lambda: regions(layout, text) != [])
        await api.commands.run("view-balance")  # callbacks have run
        assert set(regions(layout, c)) == {Region.MAIN} and not layout.docks()


@async_test
async def test_the_python_console_is_placed_so() -> None:
    async with core(own_init.activate) as (api, _):
        layout, main = client(api).layout, blank(api)
        await api.commands.run(repl)
        console = client(api).view.buffer
        assert regions(layout, console) == [Region.MAIN]
        main.show(api.buffers.create("t-text", text="t"))
        await until(lambda: regions(layout, console) == [Region.BOTTOM])
        await api.commands.run(repl)
        assert client(api).view.buffer is console and regions(layout, console) == [Region.BOTTOM]


def swap(api: PluginApi, b: Buffer, *others: Buffer) -> View:
    return api.service(ConsolePlacement).show(client(api).layout, b, instead_of=others)


@pytest.mark.parametrize("region", [Region.BOTTOM, Region.LEFT])
@async_test
async def test_one_shown_instead_of_another_takes_its_place(region: Region) -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main = client(api).layout, blank(api)
        a, b, c = (made.made[n] for n in "abc")
        main.show(api.buffers.create("t-text", text="t"))
        v = show(api, a)
        layout.move_to_region(v, region)
        show(api, c)
        layout.focus(main)
        assert swap(api, b, a) is v and layout.active is v
        assert (regions(layout, a), regions(layout, b)) == ([], [region])
        assert regions(layout, c) == [Region.BOTTOM]  # not named, so left alone


@async_test
async def test_one_already_shown_is_only_focused() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main, a, b = client(api).layout, blank(api), made.made["a"], made.made["b"]
        main.show(api.buffers.create("t-text", text="t"))
        show(api, a)
        v = show(api, b)
        layout.focus(main)
        assert swap(api, b, a) is v
        assert regions(layout, a) == [Region.BOTTOM]


@async_test
async def test_one_taking_a_docked_ones_place_returns_to_a_blank_main_area() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main, a, b = client(api).layout, blank(api), made.made["a"], made.made["b"]
        layout.open(a, region=Region.BOTTOM)
        assert swap(api, b, a) is main
        assert regions(layout, b) == [Region.MAIN] and not layout.docks()


@async_test
async def test_a_dedicated_view_isnt_taken() -> None:
    made = Consoles()
    async with core(made) as (api, _):
        layout, main, a, b = client(api).layout, blank(api), made.made["a"], made.made["b"]
        main.show(api.buffers.create("t-text", text="t"))
        api.in_scope(show(api, a)).values.set(DEDICATED, True)
        swap(api, b, a)
        assert regions(layout, a) == regions(layout, b) == [Region.BOTTOM]
