"""View chrome (ui/chrome.py) as a Client sees it: the Frame's areas, text
areas, Outlines, separator Bars and backdrop under the ``ui.view.*``
Settings and ``view-border*`` faces (core_settings.py); mouse input in
padding and gaps; and the agent floor.

HELLO's window is 80x24: the tree gets rows 0-22, the Echo Area row 23.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.chrome import MIN_CONTRAST, SEPARATOR
from kelpye.interfaces.ui.client import Bar, Frame, Mouse, MouseKind, Outline, Rect, ViewFrame
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import AtCorner, Corner, Direction, Flex, View, ViewId, Wrap
from tests.unit.interfaces.harness import Driver, async_test, core, register, view
from tests.unit.interfaces.ui.ui_helpers import agent, client, until

TREE = Rect(0, 0, 80, 23)
TEXT = "\n".join(f"line {i}" for i in range(100))


# --- helpers ----------------------------------------------------------------------------------------


def frame(d: Driver) -> Frame:
    assert d.frame is not None
    return d.frame


def drawn(d: Driver, v: View) -> ViewFrame | None:
    """``v``'s ViewFrame in the newest Frame; None before it is drawn."""
    return d.view_frame(v.id) if d.frame is not None else None


async def shown(d: Driver, v: View, pred: Callable[[ViewFrame], bool] = lambda _: True) -> ViewFrame:
    """``v``'s ViewFrame once a Frame draws it so that ``pred`` holds."""
    await until(lambda: (vf := drawn(d, v)) is not None and pred(vf))
    vf = drawn(d, v)
    assert vf is not None
    return vf


def separators(d: Driver) -> list[Bar]:
    return [b for b in frame(d).bars if "".join(r.text for r in b.runs) == SEPARATOR]


def fg(d: Driver, outline: Outline | None) -> str:
    assert outline is not None
    return frame(d).styles[outline.style].fg


def outline_fg(d: Driver, v: View) -> str | None:
    """The colour of ``v``'s Outline in the newest Frame, if it has one."""
    vf = drawn(d, v)
    return None if vf is None or vf.outline is None else frame(d).styles[vf.outline.style].fg


def right(r: Rect) -> int:
    return r.left + r.width


def bottom(r: Rect) -> int:
    return r.top + r.height


def without_mode_line(area: Rect) -> Rect:
    return Rect(area.top, area.left, area.width, area.height - 1)


def beside(api: UserApi, v: View, side: Direction = Direction.RIGHT, name: str = "b") -> View:
    return client(api).layout.open(api.buffers.create(name, text=TEXT), beside=v, side=side, focus=False)


def inside(inner: Rect, outer: Rect) -> bool:
    return (inner.left >= outer.left and inner.top >= outer.top
            and right(inner) <= right(outer) and bottom(inner) <= bottom(outer))


# --- the defaults ------------------------------------------------------------------------------------


@async_test
async def test_the_defaults_lay_out_a_split_as_before_chrome():
    """One gap column holding a ``│`` Bar on every row; no Outline; text
    is the area less its mode line."""
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        a = (await shown(d, v)).area
        b = (await shown(d, w)).area
        assert (a.left, b.left, right(b)) == (0, right(a) + 1, 80)
        assert a.top == b.top == 0 and a.height == b.height == 23
        bars = separators(d)
        assert {bar.area.left for bar in bars} == {right(a)}
        assert sorted(bar.area.top for bar in bars) == list(range(23))
        for v_ in (v, w):
            vf = drawn(d, v_)
            assert vf is not None and vf.outline is None
            assert vf.text == without_mode_line(vf.area)


@async_test
async def test_a_lone_view_fills_the_tree_and_lines_are_relative_to_text():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        v.show(api.buffers.create("b", text=TEXT))
        vf = await shown(d, v, lambda vf: d.lines(v.id)[:1] == ["line 0"])
        assert vf.area == TREE and vf.text == without_mode_line(TREE)
        assert vf.lines[0].row == 0


# --- gap and margin ------------------------------------------------------------------------------------


@async_test
async def test_a_split_h_leaves_gap_columns_between_neighbours():
    async with core(lambda api: api.values.set(cs.VIEW_GAP, (3, 0))) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        a, b = (await shown(d, v)).area, (await shown(d, w)).area
        assert b.left - right(a) == 3 and (a.left, right(b)) == (0, 80)
        assert {bar.area.left for bar in separators(d)} == {right(a)}  # the gap's first column


@async_test
async def test_a_split_v_leaves_gap_rows_between_neighbours():
    async with core(lambda api: api.values.set(cs.VIEW_GAP, (1, 2))) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v, Direction.DOWN)
        a, b = (await shown(d, v)).area, (await shown(d, w)).area
        assert b.top - bottom(a) == 2 and (a.top, bottom(b)) == (0, 23)
        assert a.width == b.width == 80
        assert separators(d) == []


@async_test
async def test_the_gap_belongs_to_the_split_so_nesting_never_doubles_it():
    async with core(lambda api: api.values.set(cs.VIEW_GAP, (2, 1))) as (api, d):
        assert d is not None
        v = view(api)
        b = beside(api, v, Direction.RIGHT, "b")
        c = beside(api, b, Direction.DOWN, "c")
        av, ab, ac = (await shown(d, v)).area, (await shown(d, b)).area, (await shown(d, c)).area
        assert ab.left - right(av) == 2 and ac.left == ab.left
        assert ac.top - bottom(ab) == 1
        assert (av.top, ab.top, right(ab), right(ac), bottom(ac), bottom(av)) == (0, 0, 80, 80, 23, 23)


@async_test
async def test_the_margin_insets_the_tree_from_the_windows_edges():
    async with core(lambda api: api.values.set(cs.VIEW_MARGIN, (2, 1))) as (api, d):
        assert d is not None
        v = view(api)
        vf = await shown(d, v)
        assert vf.area == Rect(1, 2, 76, 21)


@async_test
async def test_gap_and_margin_at_a_view_scope_are_refused():
    """Both are read only at GLOBAL: they belong to the window."""
    async with core() as (api, _):
        v = view(api)
        for setting in (cs.VIEW_GAP, cs.VIEW_MARGIN):
            with pytest.raises(ValueError):
                api.in_scope(v).values.set(setting, (2, 2))


# --- padding ----------------------------------------------------------------------------------------


@async_test
async def test_padding_insets_the_text_but_not_the_area_or_the_mode_line():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        v.show(api.buffers.create("b", text=TEXT))
        before = await shown(d, v, lambda vf: vf.mode_line is not None)
        api.in_scope(v).values.set(cs.VIEW_PADDING, (2, 1))
        vf = await shown(d, v, lambda vf: vf.text != before.text)
        a = vf.area
        assert a == before.area and vf.mode_line is not None
        assert vf.text == Rect(a.top + 1, a.left + 2, a.width - 4, a.height - 1 - 2)
        assert vf.lines[0].row == 0  # relative to text
        assert d.lines(v.id)[0] == "line 0"


@pytest.mark.security
@async_test
async def test_padding_leaves_a_labelled_views_label_row_at_the_full_width():
    async with core() as (api, d):
        assert d is not None
        with agent(api, label="Agent-T").acting():
            opened = client(api).layout.open(api.buffers.create("b", text=TEXT), focus=False)
        api.in_scope(opened).values.set(cs.SHOW_MODE_LINE, False)
        api.in_scope(opened).values.set(cs.VIEW_PADDING, (2, 1))
        vf = await shown(d, opened, lambda vf: vf.mode_line is None and vf.text.left > vf.area.left)
        drv = d

        def label() -> Bar | None:  # the label row is one of the View's header rows
            return next((b for b in frame(drv).bars if "Agent-T" in "".join(r.text for r in b.runs)
                         and inside(b.area, vf.area)), None)

        await until(lambda: label() is not None)
        bar = label()
        assert bar is not None
        assert (bar.area.left, bar.area.width) == (vf.area.left, vf.area.width)
        assert not (bar.area.top >= vf.text.top and bar.area.top < bottom(vf.text))


@async_test
async def test_padding_shrinks_so_the_text_keeps_one_column_and_one_row():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        narrow = client(api).layout.open(api.buffers.create("n", text="x"), side=Direction.LEFT,
                                         size=Flex.fixed(3), focus=False)
        api.in_scope(narrow).values.set(cs.VIEW_PADDING, (4, 4))
        vf = await shown(d, narrow, lambda vf: vf.area.width == 3)
        assert vf.text.width >= 1 and vf.text.height >= 1 and inside(vf.text, vf.area)
        assert drawn(d, v) is not None


@async_test
async def test_a_floating_views_content_sized_area_grows_by_twice_its_padding():
    async with core(lambda api: api.values.set(cs.WRAP, Wrap.OFF)) as (api, d):  # no wrap column
        assert d is not None
        f = client(api).layout.float(api.buffers.create("f", text="hello"), AtCorner(Corner.BOTTOM_RIGHT))
        before = await shown(d, f)
        assert (before.area.width, before.area.height) == (5, 1)
        api.in_scope(f).values.set(cs.VIEW_PADDING, (1, 1))
        vf = await shown(d, f, lambda vf: vf.area.width != 5)
        assert (vf.area.width, vf.area.height) == (7, 3)
        assert (right(vf.area), bottom(vf.area)) == (80, 23)
        assert vf.text == Rect(vf.area.top + 1, vf.area.left + 1, 5, 1)


@async_test
async def test_a_floats_padded_area_is_clamped_to_the_window():
    async with core() as (api, d):
        assert d is not None
        f = client(api).layout.float(api.buffers.create("f", text="x"), AtCorner(Corner.TOP_LEFT),
                                     width=80, height=23)
        api.in_scope(f).values.set(cs.VIEW_PADDING, (4, 4))
        vf = await shown(d, f, lambda vf: vf.text != vf.area)
        assert inside(vf.area, TREE)


# --- ui.view.chrome ---------------------------------------------------------------------------------


@async_test
async def test_a_view_with_chrome_off_is_a_plain_rectangle():
    def setup(api: UserApi) -> None:
        api.values.set(cs.VIEW_PADDING, (1, 1))
        api.values.set(cs.VIEW_BORDER, 2)
        api.values.set(cs.VIEW_RADIUS, 8)

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        api.in_scope(w).values.set(cs.VIEW_CHROME, False)
        plain = await shown(d, w, lambda vf: vf.outline is None)
        assert plain.text == without_mode_line(plain.area)
        styled = await shown(d, v)
        assert styled.outline is not None and (styled.outline.width, styled.outline.radius) == (2, 8)
        assert styled.text != without_mode_line(styled.area)


# --- Outline ------------------------------------------------------------------------------------------


@async_test
async def test_no_outline_while_the_border_is_0():
    async with core(lambda api: api.values.set(cs.VIEW_RADIUS, 8)) as (api, d):
        assert d is not None
        assert (await shown(d, view(api))).outline is None


@async_test
async def test_the_active_view_is_outlined_in_view_border_active_and_others_in_view_border():
    def setup(api: UserApi) -> None:
        api.values.set(cs.VIEW_BORDER, 1)
        api.values.set(cs.VIEW_RADIUS, 6)

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        active = await shown(d, v, lambda vf: vf.outline is not None)
        other = await shown(d, w, lambda vf: vf.outline is not None)
        assert active.outline is not None and (active.outline.width, active.outline.radius) == (1, 6)
        assert fg(d, active.outline) == "#569cd6" and fg(d, other.outline) == "#3c3c3c"
        client(api).layout.focus(w)
        await until(lambda: outline_fg(d, w) == "#569cd6")
        assert outline_fg(d, v) == "#3c3c3c"


@async_test
async def test_border_radius_and_faces_resolve_at_the_view():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        api.in_scope(w).values.set(cs.VIEW_BORDER, 3)
        api.in_scope(w).values.set(cs.VIEW_RADIUS, 12)
        api.in_scope(w).values.set(cs.FACE_VIEW_BORDER, Style(fg="#123456"))
        vf = await shown(d, w, lambda vf: vf.outline is not None)
        assert vf.outline is not None and (vf.outline.width, vf.outline.radius) == (3, 12)
        assert fg(d, vf.outline) == "#123456"
        assert (await shown(d, v)).outline is None


# --- separators and the backdrop ----------------------------------------------------------------------


@async_test
async def test_a_global_border_removes_the_separator_but_keeps_the_gap():
    async with core(lambda api: api.values.set(cs.VIEW_BORDER, 1)) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        a, b = (await shown(d, v)).area, (await shown(d, w)).area
        assert b.left - right(a) == 1
        assert separators(d) == []


@async_test
async def test_one_views_own_border_never_removes_the_separator():
    async with core() as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        api.in_scope(w).values.set(cs.VIEW_BORDER, 2)
        await shown(d, w, lambda vf: vf.outline is not None)
        assert separators(d)


@async_test
async def test_the_backdrop_is_the_separator_style():
    async with core(lambda api: api.values.set(cs.FACE_SEPARATOR, Style(fg="#aaaaaa", bg="#101010"))) as (api, d):
        assert d is not None
        beside(api, view(api))
        await until(lambda: d.frame is not None and bool(separators(d)))
        f = frame(d)
        assert f.styles[f.backdrop] == f.styles[separators(d)[0].style]
        assert f.styles[f.backdrop].bg == "#101010"


# --- the Echo Area ------------------------------------------------------------------------------------


@async_test
async def test_the_echo_area_has_no_chrome():
    def setup(api: UserApi) -> None:
        api.values.set(cs.VIEW_PADDING, (2, 2))
        api.values.set(cs.VIEW_BORDER, 2)
        api.values.set(cs.VIEW_RADIUS, 8)
        api.values.set(cs.VIEW_MARGIN, (2, 2))

    async with core(setup) as (api, d):
        assert d is not None
        await shown(d, view(api), lambda vf: vf.outline is not None)
        echo = frame(d).echo
        assert echo.outline is None and echo.text == echo.area
        assert (echo.area.left, echo.area.width, echo.area.top) == (0, 80, 23)


# --- the mouse ----------------------------------------------------------------------------------------


@async_test
async def test_a_click_in_a_views_padding_belongs_to_that_view_clamped_into_its_text():
    clicked: list[tuple[ViewId, int, int]] = []

    def setup(api: UserApi) -> None:
        def t_click(ctx: CommandContext) -> None:
            assert ctx.mouse is not None
            pos = ctx.mouse.pos
            assert pos is not None
            clicked.append((ctx.mouse.view.id, pos.line, pos.col))

        t_click = register(api, t_click, "t-click")
        api.keymap.bind(KeyBind("<mouse-1>", t_click))

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        api.in_scope(w).values.set(cs.VIEW_PADDING, (2, 1))
        vf = await shown(d, w, lambda vf: vf.text.left > vf.area.left)
        await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left, button=1))
        assert clicked == [(w.id, 0, 0)]


@async_test
async def test_a_click_in_a_gap_does_nothing():
    clicked: list[ViewId] = []

    def setup(api: UserApi) -> None:
        api.values.set(cs.VIEW_GAP, (3, 0))

        def t_click(ctx: CommandContext) -> None:
            assert ctx.mouse is not None
            clicked.append(ctx.mouse.view.id)

        t_click = register(api, t_click, "t-click")
        api.keymap.bind(KeyBind("<mouse-1>", t_click))

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        w = beside(api, v)
        a = (await shown(d, v)).area
        await shown(d, w)
        await d.send(Mouse(MouseKind.PRESS, 5, right(a) + 1, button=1))
        assert clicked == [] and client(api).layout.active.id == v.id


# --- the agent floor ----------------------------------------------------------------------------------


AGENT_FG = "#d7ba7d"  # view-border-agent's declared fg


def opened_by_agent(api: UserApi, *, focus: bool = False) -> View:
    with agent(api, label="Agent-T").acting():
        return client(api).layout.open(api.buffers.create("a", text=TEXT), beside=view(api), focus=focus)


@pytest.mark.security
@async_test
async def test_a_view_with_a_sub_owner_is_outlined_in_view_border_agent_with_border_0():
    async with core() as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        vf = await shown(d, opened, lambda vf: vf.outline is not None)
        assert vf.outline is not None and vf.outline.width == 1
        assert fg(d, vf.outline) == AGENT_FG
        assert (await shown(d, view(api))).outline is None


@pytest.mark.security
@async_test
async def test_the_agent_floor_holds_with_chrome_off():
    async with core() as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        api.in_scope(opened).values.set(cs.VIEW_CHROME, False)
        api.in_scope(opened).values.set(cs.VIEW_PADDING, (2, 2))
        vf = await shown(d, opened, lambda vf: vf.outline is not None)
        assert vf.outline is not None and vf.outline.width >= 1 and fg(d, vf.outline) == AGENT_FG
        assert vf.text == without_mode_line(vf.area)  # chrome off: no padding


@pytest.mark.security
@async_test
async def test_the_agent_floors_width_is_the_border_when_wider():
    async with core(lambda api: api.values.set(cs.VIEW_BORDER, 3)) as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        vf = await shown(d, opened, lambda vf: vf.outline is not None)
        assert vf.outline is not None and vf.outline.width == 3 and fg(d, vf.outline) == AGENT_FG


@pytest.mark.security
@async_test
async def test_the_agent_floor_beats_focus():
    async with core(lambda api: api.values.set(cs.VIEW_BORDER, 1)) as (api, d):
        assert d is not None
        opened = opened_by_agent(api, focus=True)
        assert client(api).layout.active.id == opened.id
        vf = await shown(d, opened, lambda vf: vf.outline is not None)
        assert fg(d, vf.outline) == AGENT_FG


@pytest.mark.security
@async_test
async def test_a_view_showing_a_sub_owners_buffer_gets_the_floor():
    async with core() as (api, d):
        assert d is not None
        with agent(api, label="Agent-T").acting():
            b = api.buffers.create("a", text=TEXT)
        v = view(api)
        v.show(b)
        vf = await shown(d, v, lambda vf: vf.outline is not None)
        assert fg(d, vf.outline) == AGENT_FG


@pytest.mark.security
@async_test
async def test_only_the_global_view_border_agent_counts():
    async with core() as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        await shown(d, opened, lambda vf: vf.outline is not None)
        with pytest.raises(ValueError):
            api.in_scope(opened).values.set(cs.FACE_VIEW_BORDER_AGENT, Style(fg="#ff0000"))
        api.values.set(cs.FACE_VIEW_BORDER_AGENT, Style(fg="#00ff00"))
        await until(lambda: outline_fg(d, opened) == "#00ff00")


@pytest.mark.security
@async_test
async def test_a_view_border_agent_fg_equal_to_the_views_bg_falls_back_to_the_declared_default():
    async with core() as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        vf = await shown(d, opened, lambda vf: vf.outline is not None)
        bg = frame(d).styles[vf.base].bg
        api.values.set(cs.FACE_VIEW_BORDER_AGENT, Style(fg=bg))
        api.in_scope(opened).values.set(cs.VIEW_RADIUS, 4)  # a visible change, so a new Frame shows it
        vf = await shown(d, opened, lambda vf: vf.outline is not None and vf.outline.radius == 4)
        assert fg(d, vf.outline) == AGENT_FG


# --- minimum contrast ---------------------------------------------------------------------------------

NEAR = "#d7ba7e"  # one step from view-border-agent's #d7ba7d: unequal, but invisible
BASE_0, BASE_5 = cs.DEFAULT_PALETTE["base-0"], cs.DEFAULT_PALETTE["base-5"]


def contrast(a: str, b: str) -> float:
    """The WCAG 2 contrast ratio of two ``#rrggbb`` colours."""

    def luminance(c: str) -> float:
        def channel(v: int) -> float:
            s = v / 255
            return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

        r, g, b = (channel(int(c[i:i + 2], 16)) for i in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_min_contrast_is_3() -> None:
    assert MIN_CONTRAST == 3.0
    assert contrast("#d7ba7d", NEAR) < MIN_CONTRAST <= contrast(BASE_0, NEAR)


@pytest.mark.security
@pytest.mark.parametrize("where", ["global", "buffer"])
@async_test
async def test_the_agent_outline_keeps_a_minimum_contrast_with_a_near_equal_bg(where: str):
    """Its face, its declared default and base-5 all fall short against
    NEAR, so the Outline is base-0, the next in line."""
    async with core() as (api, d):
        assert d is not None
        opened = opened_by_agent(api)
        target = api if where == "global" else api.in_scope(opened.buffer)
        target.values.set(cs.FACE_DEFAULT, Style(fg="#000000", bg=NEAR))
        vf = await shown(d, opened, lambda vf: vf.outline is not None and frame(d).styles[vf.base].bg == NEAR)
        assert contrast(fg(d, vf.outline), NEAR) >= MIN_CONTRAST
        assert fg(d, vf.outline) == BASE_0


def labelled_mode_line_style(d: Driver, v: View) -> tuple[str, str, bool]:
    vf = drawn(d, v)
    assert vf is not None and vf.mode_line is not None and vf.mode_line[0].text.strip() == "Agent-T"
    s = frame(d).styles[vf.mode_line[0].style]
    return s.fg, s.bg, s.bold


async def labelled(api: UserApi, d: Driver) -> View:
    """The first View, showing an agent's Buffer, so its mode line starts with the Owner Label."""
    with agent(api, label="Agent-T").acting():
        b = api.buffers.create("a", text=TEXT)
    v = view(api)
    v.show(b)
    await shown(d, v, lambda vf: vf.mode_line is not None and vf.mode_line[0].text.strip() == "Agent-T")
    return v


@pytest.mark.security
@async_test
async def test_the_owner_label_ignores_a_hostile_global_face_default():
    """It is drawn over the built-in face.default: base-0 on base-5, bold."""
    hostile = Style(fg="#d7ba7d", bg="#d7ba7d")
    async with core(lambda api: api.values.set(cs.FACE_DEFAULT, hostile)) as (api, d):
        assert d is not None
        v = await labelled(api, d)
        assert labelled_mode_line_style(d, v) == (BASE_0, BASE_5, True)


@pytest.mark.security
@pytest.mark.parametrize("setting", [cs.FACE_DEFAULT, cs.FACE_OWNER_LABEL], ids=lambda s: s.name)
@async_test
async def test_the_owner_label_keeps_a_minimum_contrast(setting: Any):
    """A near-equal face.default changes nothing; a near-equal owner-label
    falls back to its declared default over the built-in face.default."""
    async with core(lambda api: api.values.set(setting, Style(fg="#d7ba7d", bg=NEAR))) as (api, d):
        assert d is not None
        v = await labelled(api, d)
        fg_, bg_, bold = labelled_mode_line_style(d, v)
        assert contrast(fg_, bg_) >= MIN_CONTRAST and (fg_, bg_, bold) == (BASE_0, BASE_5, True)
