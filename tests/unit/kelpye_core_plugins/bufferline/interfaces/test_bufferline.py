"""The bundled ``bufferline`` Plugin (kelpye_core_plugins/bufferline/interfaces): a
1-row bar of tabs at the top of every Client's Layout, the strip's stable
order, how it draws, its Commands, mouse keys and Agent Tool.

Every test runs the starter (evil, editing's commands, the agent
Plugin) and then enables ``BufferlinePlugin`` with the test's Settings.
The bar is observed as a Client sees it: the Frame's text and styles for
the bar View, and mouse presses at the columns where a tab is drawn. Test
Buffers are named ``t-...``, so the core's own (``*scratch*`` ...) can be
told apart; tests that count tabs filter to ``t-`` Buffers.
"""

from __future__ import annotations

from kelpye_core_plugins import starter

import asyncio
import dataclasses
import json
import re
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.config.scope import ScopeKind, ScopeRef
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, DEDICATED, FOCUSABLE, SHOW_MODE_LINE
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins.bufferline.interfaces import (
    AGENT_LIST,
    AUTO_HIDE,
    BAR_KEYS,
    BUFFERLINE,
    CLICK,
    CLOSE_CLICK,
    CLOSE_LEFT,
    CLOSE_OTHERS,
    CLOSE_RIGHT,
    FACE_ACTIVE,
    FACE_HIDDEN,
    FACE_VISIBLE,
    FACES,
    FILTER,
    GOTO,
    INSERT,
    MOVE,
    NEXT,
    PICK,
    PICK_LETTERS,
    PLUGIN,
    PREVIOUS,
    SCOPE,
    SETTINGS,
    TOGGLE,
)
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye.interfaces.runtime.agent import AgentTool
from kelpye.interfaces.runtime.command import ClientContext, CommandUnavailable, Unattended
from kelpye.interfaces.runtime.events import SettingChanged
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import Plugin, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye.interfaces.ui.client import Mouse, MouseKind
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import Container, Direction, Flex, Leaf, Mode, View, ViewDedicated
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    agent,
    allow_agents,
    async_test,
    clients_core,
    core,
    edit,
    file,
    isolate_state,
    logged,
    prompted,
)
from tests.unit.interfaces.ui.ui_helpers import client, until

WAIT = 5.0
RED, GREEN, BLUE = "#ff0000", "#00ff00", "#0000ff"
NARROW = dataclasses.replace(HELLO, width=40)


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


# --- setup ------------------------------------------------------------------------------------


def bufferline_plugin() -> type[Plugin]:
    """The bundled Plugin class, as ``init.py`` imports it. Imported here so
    each test fails on its own until it exists."""
    from kelpye_core_plugins import BufferlinePlugin  # type: ignore[attr-defined]

    return BufferlinePlugin  # type: ignore[no-any-return]


def with_bufferline(
    *, agents: bool = False, then: Callable[[UserApi], None] | None = None, **config: Any
) -> Callable[[UserApi], None]:
    """the starter, then ``BufferlinePlugin`` with ``config``. With
    ``agents``, ``agent.permissions`` allows Agent Tools (``allow_agents``).
    ``then`` runs last, as the user's config code."""
    cls = bufferline_plugin()

    def init(api: UserApi) -> None:
        starter.activate(api)
        api.enable(cls, **config)
        api.bind_keys(cls)
        if agents:
            allow_agents(api)
        if then is not None:
            then(api)

    return init


def only_t(b: Buffer) -> bool:
    return b.name.startswith("t-")


def coloured(api: UserApi) -> None:
    """Tell the three tab faces apart by foreground colour."""
    for setting, fg in zip(FACES, (RED, GREEN, BLUE), strict=True):
        api.values.set(setting, Style(fg=fg, bg="#000000", reverse=False))


# --- observing the bar ------------------------------------------------------------------------

TAB = re.compile(r"(\S+) (t-[^\s●]+)( ●)? ")
"""A ``t-`` tab as drawn: `` {ordinal or pick letter} {name}[ ●] ``."""


def bars(c: ClientContext) -> list[View]:
    return [v for v in c.layout.views() if v.buffer.type == BUFFERLINE]


def the_bar(api: UserApi, c: ClientContext | None = None) -> View:
    [bar] = bars(c or client(api))
    return bar


def main(api: UserApi) -> View:
    """The active View: never the bar."""
    return client(api).layout.active


def line(d: Driver, bar: View) -> str:
    """The bar's one row in the newest Frame; "" while it isn't drawn."""
    if d.frame is None or d.view_frame(bar.id) is None:
        return ""
    rows = d.lines(bar.id)
    return rows[0] if rows else ""


def tabs(d: Driver, bar: View) -> list[tuple[str, str, bool]]:
    """``(label, name, modified)`` of each drawn ``t-`` tab, left to right."""
    return [(m.group(1), m.group(2), m.group(3) is not None) for m in TAB.finditer(line(d, bar))]


def names(d: Driver, bar: View) -> list[str]:
    return [name for _, name, _ in tabs(d, bar)]


async def drawn(d: Driver, api: UserApi, pred: Callable[[list[str]], bool]) -> View:
    """Wait until there is one bar, drawn, and the names of its ``t-`` tabs satisfy ``pred``."""

    def check() -> bool:
        found = bars(client(api))
        return (len(found) == 1 and d.frame is not None and d.view_frame(found[0].id) is not None
                and pred(names(d, found[0])))

    await until(check, timeout=WAIT)
    return the_bar(api)


async def strip(d: Driver, api: UserApi, *expected: str) -> View:
    """Wait until the bar's ``t-`` tabs are exactly ``expected``, in order."""
    return await drawn(d, api, lambda got: got == list(expected))


def ordinal(d: Driver, bar: View, name: str) -> int:
    [label] = [label for label, n, _ in tabs(d, bar) if n == name]
    return int(label)


def fg_at(d: Driver, bar: View, text: str) -> str:
    """The foreground colour the bar draws ``text`` in."""
    assert d.frame is not None
    vf = d.view_frame(bar.id)
    assert vf is not None
    cells: list[int] = []
    for run in vf.lines[0].runs:
        cells.extend([run.style] * len(run.text))
    return d.frame.styles[cells[line(d, bar).index(text)]].fg


async def press_at(d: Driver, bar: View, text: str, button: int = 1) -> None:
    """Press and release mouse ``button`` on the bar where ``text`` is drawn."""
    vf = d.view_frame(bar.id)
    assert vf is not None
    col = vf.area.left + vf.gutter_width + line(d, bar).index(text)
    await d.send(Mouse(MouseKind.PRESS, vf.area.top, col, button=button))
    await d.send(Mouse(MouseKind.RELEASE, vf.area.top, col, button=button))


_makers: weakref.WeakKeyDictionary[UserApi, ChildRegistrar] = weakref.WeakKeyDictionary()


def create(api: UserApi, *names: str) -> list[Buffer]:
    """Listed Buffers, owned by a child of the test's ``user`` Plugin so ``guard`` may guard them."""
    maker = _makers.get(api)
    if maker is None:
        maker = _makers[api] = api.child("t-maker")
    with maker.acting():
        return [api.buffers.create(n) for n in names]


def prompt_text(api: UserApi) -> str:
    active = client(api).prompt.active
    assert active is not None, "no prompt"
    return "\n".join([active.label, *(c.label for c in active.candidates)])


def answer(api: UserApi, label: str) -> None:
    prompt = client(api).prompt
    active = prompt.active
    assert active is not None, "no prompt"
    labels = [c.label for c in active.candidates]
    prompt.select(labels.index(label))
    prompt.accept()


async def finish(task: asyncio.Task[Any]) -> None:
    try:
        await asyncio.wait_for(task, WAIT)
    except asyncio.TimeoutError:
        raise
    except Exception:
        pass


def guard(api: UserApi, buffer: Buffer, reason: str) -> None:
    async def check(_: Buffer) -> str | None:
        return reason

    with _makers[api].acting():
        api.buffers.guard_close(buffer, check)


def is_open(api: UserApi, buffer: Buffer) -> bool:
    return api.buffers.get(buffer.id) is not None


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


# --- the Plugin, its Settings and permissions ---------------------------------------------------


@async_test
async def test_the_contract_names_and_the_plugin_name() -> None:
    cls = bufferline_plugin()
    assert cls.name == PLUGIN
    assert BUFFERLINE.is_a(BUFFERLINE) and BUFFERLINE.owned
    async with core(lambda api: api.enable(cls)) as (api, _):
        for name in (NEXT, PREVIOUS, GOTO, MOVE, PICK, CLOSE_OTHERS, CLOSE_LEFT, CLOSE_RIGHT,
                     TOGGLE, CLICK, CLOSE_CLICK):
            assert api.commands.get(name) is not None, name
        tools = {t.name: t for t in api.extension_types(AgentTool)}
        assert AGENT_LIST in tools and tools[AGENT_LIST].read_only


@pytest.mark.security
def test_settings_are_read_globally_so_no_directory_file_sets_them() -> None:
    for setting in SETTINGS:
        assert setting.read_at == "global" and setting.workspace is None, setting.name
    assert FILTER.code_only
    for setting in FACES:
        assert setting.workspace in (None, "trusted"), setting.name  # an untrusted Workspace can't restyle tabs
    assert (SCOPE.default, INSERT.default, FILTER.default, AUTO_HIDE.default) == ("global", "end", None, False)


def test_settings_validate() -> None:
    assert SCOPE.validate is not None and INSERT.validate is not None and FILTER.validate is not None
    with pytest.raises(ValueError):
        SCOPE.validate("view")
    with pytest.raises(ValueError):
        INSERT.validate("start")
    with pytest.raises(ValueError):
        FILTER.validate("t-*")
    assert INSERT.validate("after-current") == "after-current"


@pytest.mark.security
@async_test
async def test_the_plugin_adds_no_agent_permission_rules() -> None:
    cls = bufferline_plugin()
    async with core(lambda api: api.enable(cls)) as (api, _):  # no starter: no agent.permissions keys
        for name in (AGENT_LIST, GOTO, MOVE, PICK, CLOSE_OTHERS, TOGGLE, CLICK):
            assert api.agent_permissions.decide(name).policy == "prompt", name


# --- the bar ------------------------------------------------------------------------------------


@async_test
async def test_enabling_opens_a_one_row_bar_at_the_top_that_never_takes_focus() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        layout = client(api).layout
        bar = await drawn(d, api, lambda _: True)
        root = layout.root
        assert isinstance(root, Container) and root.mode == Mode.SPLIT_V
        assert root.children[0] == Leaf(bar.id) and root.flex[0] == Flex.fixed(1)
        assert layout.active.id != bar.id and layout.active.buffer.type != BUFFERLINE
        assert bar.buffer not in api.buffers.all()  # unlisted
        await until(lambda: (vf := d.view_frame(bar.id)) is not None and vf.mode_line is None)
        vf = d.view_frame(bar.id)
        assert vf is not None and vf.area.top == 0 and vf.area.height == 1 and vf.gutter_width == 0


@async_test
async def test_the_bar_spans_main_only_and_a_docked_view_never_becomes_the_active_tab() -> None:
    async with core(with_bufferline(then=coloured)) as (api, d):
        assert d is not None
        layout = client(api).layout
        bar = await drawn(d, api, lambda _: True)
        work = layout.active
        work.show(api.buffers.create("t-work"))
        docked = layout.open(api.buffers.create("t-docked"), region=Region.LEFT)
        assert layout.region_of(bar) is Region.MAIN and layout.active is docked

        def placed() -> bool:
            b, m = d.view_frame(bar.id), d.view_frame(docked.id)
            return b is not None and m is not None and b.area.left > m.area.left + m.area.width - 1

        await until(placed)
        await drawn(d, api, lambda got: sorted(got) == ["t-docked", "t-work"])
        assert (fg_at(d, bar, "t-work"), fg_at(d, bar, "t-docked")) == (RED, GREEN)  # active, visible


@async_test
async def test_the_bar_is_unfocusable_and_dedicated_at_its_own_view() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        bar = await drawn(d, api, lambda _: True)
        layout = client(api).layout
        for setting in (FOCUSABLE, DEDICATED):
            got = api.settings.resolve(setting, bar)
            assert got.provenance.scope == ScopeRef(ScopeKind.VIEW, bar.id), setting.name
        assert not api.settings.get(FOCUSABLE, bar) and api.settings.get(DEDICATED, bar)
        # only the mode line is set at the type, so other Views of it aren't locked
        assert api.settings.get(SHOW_MODE_LINE, BUFFERLINE) is False
        assert api.settings.get(FOCUSABLE, BUFFERLINE) is True and api.settings.get(DEDICATED, BUFFERLINE) is False
        with pytest.raises(ValueError):
            layout.focus(bar)
        with pytest.raises(ViewDedicated):
            bar.show(api.buffers.create("t-x"))
        assert layout.neighbor(main(api), Direction.UP) is None


@async_test
async def test_close_other_views_leaves_the_bar() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        bar = await drawn(d, api, lambda _: True)
        client(api).layout.split(main(api), Direction.RIGHT)
        await api.commands.run("view-others-close")
        assert [v.id for v in bars(client(api))] == [bar.id]


@async_test
async def test_a_client_attached_later_gets_a_bar_too() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        await drawn(d, api, lambda _: True)
        d2 = Driver(await clients_core(api).attach(HELLO))
        try:
            second = api.clients()[-1]
            await until(lambda: len(bars(second)) == 1)
            bar2 = the_bar(api, second)
            assert second.layout.active.id != bar2.id
            await until(lambda: d2.frame is not None and d2.view_frame(bar2.id) is not None)
        finally:
            await d2.close()


@async_test
async def test_disabling_removes_every_bar_and_restores_next_buffer() -> None:
    cls = bufferline_plugin()
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        await drawn(d, api, lambda _: True)
        for name in (NEXT, PREVIOUS):
            spec = api.commands.get(name)
            assert spec is not None and spec.provenance.source == PLUGIN and spec.shadows is not None, name
        api.disable(cls)
        await until(lambda: not bars(client(api)))
        for name in (NEXT, PREVIOUS):
            spec = api.commands.get(name)
            assert spec is not None and spec.provenance.source != PLUGIN, name


# --- the strip's order --------------------------------------------------------------------------


@async_test
async def test_tabs_are_in_creation_order_whatever_is_shown() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        a, b, c = create(api, "t-a", "t-b", "t-c")
        for buf in (c, a, b):
            main(api).show(buf)
        assert [x.name for x in api.buffers.all() if only_t(x)] == ["t-b", "t-a", "t-c"]  # MRU
        await strip(d, api, "t-a", "t-b", "t-c")


@async_test
async def test_after_current_inserts_right_after_the_active_tab() -> None:
    async with core(with_bufferline(insert="after-current")) as (api, d):
        assert d is not None
        [a] = create(api, "t-a")
        main(api).show(a)
        create(api, "t-b")
        main(api).show(a)
        create(api, "t-c")
        await strip(d, api, "t-a", "t-c", "t-b")


@async_test
async def test_closed_buffers_leave_and_ordinals_close_up() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        _, b, _ = create(api, "t-a", "t-b", "t-c")
        bar = await strip(d, api, "t-a", "t-b", "t-c")
        first = ordinal(d, bar, "t-a")
        assert [ordinal(d, bar, n) for n in ("t-b", "t-c")] == [first + 1, first + 2]
        api.buffers.close(b)
        bar = await strip(d, api, "t-a", "t-c")
        assert ordinal(d, bar, "t-c") == first + 1


@async_test
async def test_unlisted_and_filtered_buffers_have_no_tab() -> None:
    async with core(with_bufferline(filter=lambda b: not b.name.startswith("t-skip"))) as (api, d):
        assert d is not None
        create(api, "t-a", "t-skip-b")
        api.buffers.create("t-unlisted", listed=False)
        create(api, "t-c")
        await strip(d, api, "t-a", "t-c")


@async_test
async def test_buffers_open_before_enabling_get_tabs() -> None:
    cls = bufferline_plugin()

    def setup(api: UserApi) -> None:
        starter.activate(api)
        create(api, "t-early")
        api.enable(cls)

    async with core(setup) as (api, d):
        assert d is not None
        create(api, "t-late")
        await strip(d, api, "t-early", "t-late")


# --- drawing --------------------------------------------------------------------------------------


@async_test
async def test_tabs_draw_ordinal_name_modified_mark_and_state_faces(tmp_path: Path) -> None:
    async with core(with_bufferline(then=coloured)) as (api, d):
        assert d is not None
        a = await api.buffers.open(file(tmp_path, "t-a.txt", "x\n"))
        b, c = create(api, "t-b", "t-c")
        edit(a, Position(0, 0), "y")
        assert a.modified
        layout = client(api).layout
        main(api).show(a)
        other = layout.split(main(api), Direction.RIGHT, focus=False)
        other.show(b)
        bar = await strip(d, api, "t-a.txt", "t-b", "t-c")
        assert [(m, n) for _, n, m in tabs(d, bar)] == [(True, "t-a.txt"), (False, "t-b"), (False, "t-c")]
        assert "t-a.txt ●" in line(d, bar) and "●" not in line(d, bar).split("t-a.txt ●", 1)[1]
        first = ordinal(d, bar, "t-a.txt")
        assert [ordinal(d, bar, n) for n in ("t-b", "t-c")] == [first + 1, first + 2]
        await until(lambda: fg_at(d, bar, "t-a.txt") == RED)
        assert (fg_at(d, bar, "t-b"), fg_at(d, bar, "t-c")) == (GREEN, BLUE)
        main(api).show(c)
        await until(lambda: fg_at(d, bar, "t-c") == RED)
        assert fg_at(d, bar, "t-a.txt") == BLUE


@async_test
async def test_tab_faces_inherit_the_core_tab_faces() -> None:
    assert FACE_ACTIVE.default.inherit == ("tab-active",)
    assert FACE_VISIBLE.default.inherit == ("tab",) and FACE_HIDDEN.default.inherit == ("tab",)


LONG = [f"t-{i}-overflowing" for i in range(10)]


def overflow(text: str) -> tuple[int, int]:
    """The ``‹ N`` and ``M ›`` counts drawn, 0 when absent."""
    left = re.search(r"‹ (\d+)", text)
    right = re.search(r"(\d+) ›", text)
    return (int(left.group(1)) if left else 0, int(right.group(1)) if right else 0)


@async_test
async def test_overflow_keeps_the_active_tab_whole_and_counts_the_rest() -> None:
    async with core(with_bufferline(filter=only_t), hello=NARROW) as (api, d):
        assert d is not None
        bufs = create(api, *LONG)
        for i in (9, 0, 5):
            main(api).show(bufs[i])
            bar = await drawn(d, api, lambda got, i=i: LONG[i] in got)
            shown = names(d, bar)
            left, right = overflow(line(d, bar))
            assert left + len(shown) + right == len(LONG), (i, line(d, bar))
            assert shown == LONG[left:left + len(shown)]
            assert (left == 0) == (i == 0) and (right == 0) == (i == 9)


@async_test
async def test_clicking_an_overflow_count_shows_the_nearest_tab_left_out() -> None:
    async with core(with_bufferline(filter=only_t), hello=NARROW) as (api, d):
        assert d is not None
        bufs = create(api, *LONG)
        main(api).show(bufs[0])
        bar = await drawn(d, api, lambda got: LONG[0] in got)
        n = len(names(d, bar))
        await press_at(d, bar, "›")
        await until(lambda: main(api).buffer is bufs[n])


# --- commands -------------------------------------------------------------------------------------


@async_test
async def test_next_and_previous_follow_the_strip_and_wrap() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        a, b, c = create(api, "t-a", "t-b", "t-c")
        for buf in (c, a, b):
            main(api).show(buf)
        await api.commands.run(NEXT)
        assert main(api).buffer is c
        await api.commands.run(NEXT)
        assert main(api).buffer is a
        await api.commands.run(PREVIOUS)
        assert main(api).buffer is c


@async_test
async def test_goto_shows_the_nth_tab() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        _, b, _ = create(api, "t-a", "t-b", "t-c")
        await api.commands.run(GOTO, n=2)
        assert main(api).buffer is b
        with pytest.raises(ValueError):
            await api.commands.run(GOTO, n=4)
        assert main(api).buffer is b


@async_test
async def test_move_left_and_right_reorder_and_stop_at_the_edges() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        _, b, _ = create(api, "t-a", "t-b", "t-c")
        main(api).show(b)
        await api.commands.run(MOVE, direction="left")
        await strip(d, api, "t-b", "t-a", "t-c")
        await api.commands.run(MOVE, direction="left")
        await strip(d, api, "t-b", "t-a", "t-c")
        await api.commands.run(MOVE, direction="right")
        await api.commands.run(MOVE, direction="right")
        await strip(d, api, "t-a", "t-c", "t-b")
        await api.commands.run(NEXT)  # the new order is the one buffer-next follows
        assert main(api).buffer.name == "t-a"


@async_test
async def test_pick_letters_the_drawn_tabs_from_the_left_and_shows_the_tab_typed() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        _, b = create(api, "t-a", "t-b")
        bar = await strip(d, api, "t-a", "t-b")
        task = asyncio.create_task(api.commands.run(PICK))
        await until(lambda: [label for label, _, _ in tabs(d, bar)] == list(PICK_LETTERS[:2]))
        await d.press(PICK_LETTERS[1])
        await asyncio.wait_for(task, WAIT)
        assert main(api).buffer is b
        await until(lambda: all(label.isdigit() for label, _, _ in tabs(d, bar)))


@async_test
async def test_pick_letters_start_at_the_leftmost_drawn_tab_when_scrolled() -> None:
    async with core(with_bufferline(filter=only_t), hello=NARROW) as (api, d):
        assert d is not None
        bufs = create(api, *LONG)
        main(api).show(bufs[9])
        bar = await drawn(d, api, lambda got: LONG[9] in got)
        shown = names(d, bar)
        task = asyncio.create_task(api.commands.run(PICK))
        await until(lambda: tabs(d, bar)[:1] == [(PICK_LETTERS[0], shown[0], False)])
        await d.press(PICK_LETTERS[0])
        await asyncio.wait_for(task, WAIT)
        assert main(api).buffer.name == shown[0]


@async_test
async def test_pick_is_interactive_only() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        create(api, "t-a", "t-b")
        with pytest.raises(Unattended):
            await api.commands.run(PICK, unattended=True)


@async_test
async def test_pick_cancelled_with_c_g_changes_nothing() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        create(api, "t-a", "t-b")
        bar = await strip(d, api, "t-a", "t-b")
        before = main(api).buffer
        task = asyncio.create_task(api.commands.run(PICK))
        await until(lambda: any(not label.isdigit() for label, _, _ in tabs(d, bar)))
        await d.press("C-g")
        await finish(task)
        assert main(api).buffer is before
        await until(lambda: all(label.isdigit() for label, _, _ in tabs(d, bar)))


@pytest.mark.parametrize(
    ("name", "from_", "left"),
    [
        (CLOSE_OTHERS, "t-b", ["t-b"]),
        (CLOSE_LEFT, "t-c", ["t-c", "t-d"]),
        (CLOSE_RIGHT, "t-b", ["t-a", "t-b"]),
    ],
)
@async_test
async def test_close_commands_close_the_right_tabs(name: str, from_: str, left: list[str]) -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        bufs = {b.name: b for b in create(api, "t-a", "t-b", "t-c", "t-d")}
        main(api).show(bufs[from_])
        await api.commands.run(name)
        assert sorted(n for n, b in bufs.items() if is_open(api, b)) == left
        await strip(d, api, *left)
        assert any(b.name == "*scratch*" for b in api.buffers.all())  # a Buffer with no tab isn't closed


@async_test
async def test_close_others_asks_for_guarded_buffers_and_no_keeps_only_that_one() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        a, b, c = create(api, "t-a", "t-b", "t-c")
        guard(api, a, "t-busy")
        main(api).show(b)
        task = asyncio.create_task(api.commands.run(CLOSE_OTHERS))
        await prompted(api)
        assert "t-busy" in prompt_text(api)
        answer(api, "no")
        await finish(task)
        assert is_open(api, a) and is_open(api, b) and not is_open(api, c)


@async_test
async def test_close_with_force_doesnt_ask() -> None:
    async with core(with_bufferline(filter=only_t)) as (api, d):
        assert d is not None
        a, b = create(api, "t-a", "t-b")
        guard(api, a, "t-busy")
        main(api).show(b)
        await asyncio.wait_for(api.commands.run(CLOSE_OTHERS, force=True), WAIT)
        assert not is_open(api, a) and is_open(api, b)


# --- the mouse --------------------------------------------------------------------------------------


@async_test
async def test_clicking_a_tab_shows_it_in_the_active_view_which_keeps_focus() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        _, b = create(api, "t-a", "t-b")
        before = main(api)
        bar = await strip(d, api, "t-a", "t-b")
        await press_at(d, bar, "t-b")
        await until(lambda: before.buffer is b)
        assert main(api).id == before.id


@async_test
async def test_middle_click_closes_a_tab_asking_like_the_close_commands() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        a, b = create(api, "t-a", "t-b")
        guard(api, a, "t-busy")
        bar = await strip(d, api, "t-a", "t-b")
        await press_at(d, bar, "t-b", button=2)
        await until(lambda: not is_open(api, b))
        await strip(d, api, "t-a")
        await press_at(d, bar, "t-a", button=2)
        await prompted(api)
        assert "t-busy" in prompt_text(api)
        answer(api, "no")
        await asyncio.sleep(0.05)
        assert is_open(api, a)


@async_test
async def test_the_plugin_binds_every_mouse_key_at_its_type() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        bar = await drawn(d, api, lambda _: True)
        for keys, name in BAR_KEYS.items():
            got = api.keys.resolve(parse_keys(keys), bar, bar.key_state)
            assert isinstance(got, Bound) and got.command == name, keys
            assert got.scope == ScopeRef(ScopeKind.BUFFER_TYPE, BUFFERLINE.name), keys
        assert (BAR_KEYS["<mouse-1>"], BAR_KEYS["<mouse-2>"]) == (CLICK, CLOSE_CLICK)


@async_test
async def test_click_commands_are_unavailable_outside_the_bar() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        bar = await drawn(d, api, lambda _: True)
        for name in (CLICK, CLOSE_CLICK):
            got = api.commands.unavailable(name, main(api))
            assert got is not None and got.rule == "applies-to", name
            assert api.commands.unavailable(name, bar) is None, name
        with pytest.raises(CommandUnavailable):
            await api.commands.run(CLICK)


# --- auto_hide and toggle ---------------------------------------------------------------------------


@async_test
async def test_auto_hide_hides_the_bar_with_at_most_one_tab() -> None:
    async with core(with_bufferline(auto_hide=True, filter=only_t)) as (api, d):
        assert d is not None
        await asyncio.sleep(0.05)
        assert not bars(client(api))
        create(api, "t-a")
        await asyncio.sleep(0.05)
        assert not bars(client(api))
        [b] = create(api, "t-b")
        await strip(d, api, "t-a", "t-b")
        api.buffers.close(b)
        await until(lambda: not bars(client(api)))


@async_test
async def test_toggle_hides_and_shows_this_clients_bar_without_changing_configuration() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        await drawn(d, api, lambda _: True)
        first = client(api)
        d2 = Driver(await clients_core(api).attach(HELLO))
        try:
            second = api.clients()[-1]
            await until(lambda: len(bars(first)) == 1 and len(bars(second)) == 1)
            def configuration() -> int:  # a bar's own View Scope values come and go with it
                return sum(1 for r in logged(api, SettingChanged) if r.event.at.kind != ScopeKind.VIEW)

            changed = configuration()
            await api.commands.run(TOGGLE, view=first.layout.active)
            await until(lambda: not bars(first))
            assert len(bars(second)) == 1  # another Client keeps its bar
            await api.commands.run(TOGGLE, view=first.layout.active, show=False)  # setting it is idempotent
            assert not bars(first)
            await api.commands.run(TOGGLE, view=first.layout.active)
            await until(lambda: len(bars(first)) == 1)
            assert configuration() == changed
        finally:
            await d2.close()


@async_test
async def test_a_bar_closed_by_something_else_comes_back() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        bar = await drawn(d, api, lambda _: True)
        client(api).layout.close(bar)
        await until(lambda: len(bars(client(api))) == 1)


@async_test
async def test_toggle_doesnt_override_auto_hide() -> None:
    async with core(with_bufferline(auto_hide=True, filter=only_t)) as (api, d):
        assert d is not None
        await api.commands.run(TOGGLE, show=True)
        await asyncio.sleep(0.05)
        assert not bars(client(api))


# --- the Agent Tool ---------------------------------------------------------------------------------


@async_test
async def test_agent_bufferline_list_returns_tabs_in_order_with_states() -> None:
    async with core(with_bufferline(agents=True)) as (api, d):
        assert d is not None
        a, b, c = create(api, "t-a", "t-b", "t-c")
        main(api).show(b)
        client(api).layout.split(main(api), Direction.RIGHT, focus=False).show(c)
        await strip(d, api, "t-a", "t-b", "t-c")
        channel = await agent(api, d)
        got = payload(await channel.call(AGENT_LIST, {}))
        assert set(got) == {"tabs", "shown"} and got["shown"] is True
        all_tabs = got["tabs"]
        assert [t["ordinal"] for t in all_tabs] == list(range(1, len(all_tabs) + 1))
        mine = [t for t in all_tabs if t["name"].startswith("t-")]
        assert [(t["id"], t["name"], t["modified"], t["state"]) for t in mine] == [
            (str(a.id), "t-a", False, "hidden"),
            (str(b.id), "t-b", False, "active"),
            (str(c.id), "t-c", False, "visible"),
        ]
        assert all(set(t) == {"id", "name", "ordinal", "modified", "state"} for t in all_tabs)


# --- the keys and Agent Permissions it offers --------------------------------------------------------


@async_test
async def test_the_starter_places_its_offered_keys_in_normal_state() -> None:
    async with core(with_bufferline()) as (api, d):
        assert d is not None
        v = main(api)
        for keys, command, args in (("SPC b j", PICK, ()), ("SPC b o", CLOSE_OTHERS, ()),
                                    ("SPC b >", MOVE, (("direction", "right"),)), ("] b", NEXT, ()),
                                    ("[ b", PREVIOUS, ()), ("M-3", GOTO, (("n", 3),))):
            got = api.keys.resolve(parse_keys(keys), v, NORMAL)
            assert isinstance(got, Bound) and (got.command, got.args) == (command, args), keys


@pytest.mark.security
@async_test
async def test_its_offered_rules_let_agents_navigate_but_ask_before_closing() -> None:
    async with core(with_bufferline()) as (api, _):
        decide: Callable[[str], str] = lambda n: api.agent_permissions.decide(n).policy  # noqa: E731
        for name in (AGENT_LIST, NEXT, PREVIOUS, GOTO, MOVE, PICK, TOGGLE):
            assert decide(name) == "allow", name
        for name in (CLOSE_OTHERS, CLOSE_LEFT, CLOSE_RIGHT, CLOSE_CLICK):
            assert decide(name) == "prompt", name
        assert "*" not in api.settings.get(AGENT_PERMISSIONS)  # unlisted is prompt

