"""Frame building: faces, lines, gutters, Virtual Text, mode lines, bars,
floats and the cursor (implementations/core/frame.py, geometry.py,
faces.py). Driven through a Client reading Frames.
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.ui.keymap import KeyBind

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.ui.client import CursorShape, ResolvedStyle
from kelpye.interfaces.ui.decoration import EmbedBlock, GutterMark, Placement, Span, VirtualText
from kelpye.interfaces.ui.embed import Asset, EmbedInstance, Page
from kelpye.interfaces.ui.style import Style, StyledRun
from kelpye.interfaces.ui.view import AtCorner, AtPosition, Corner, Direction, Mode, Wrap
from tests.unit.implementations.core.presentation_helpers import (
    bar_texts,
    client,
    gutter,
    line_at,
    style_at,
    styled,
    text,
    view_frame,
)
from tests.unit.interfaces.harness import async_test, cmd, view

_PALETTE = cs.DEFAULT_PALETTE
FG, BG = _PALETTE["base-5"], _PALETTE["base-0"]  # "#d4d4d4", "#1e1e1e"
DEFAULT = ResolvedStyle(FG, BG)
REVERSED = ResolvedStyle(BG, FG)
SELECTED = ResolvedStyle(FG, _PALETTE["base-2"])  # selection: bg base-2, no longer reverse
SURFACE = ResolvedStyle(FG, _PALETTE["base-1"])  # mode-line and tab-active inherit surface
MUTED = ResolvedStyle(_PALETTE["base-3"], BG)  # tab inherits muted



def R(a: int, b: int, c: int, d: int) -> Range:
    return Range(P(a, b), P(c, d))


async def showing(api, rec, body: str):  # type: ignore[no-untyped-def]
    """Show a new Buffer with ``body`` in the active View."""
    v = view(api)
    b = api.buffers.create("t", text=body)
    v.show(b)
    return v, b


# --- faces --------------------------------------------------------------------------------


@async_test
async def test_style_zero_is_the_default_face_at_user_scope() -> None:
    async with client(lambda api: api.values.set(cs.FACE_DEFAULT, Style(fg="#111111", bg="#222222"))) as (_, d):
        assert d.frame is not None
        assert d.frame.styles[0] == ResolvedStyle("#111111", "#222222")


@async_test
async def test_faces_resolve_through_scopes_with_inherit_and_reverse() -> None:
    kw = cs.face("t-kw", Style(fg="#ff0000", inherit=("t-base",)))
    base = cs.face("t-base", Style(bold=True, bg="#000001"))
    rev = cs.face("t-rev", Style(fg="#00ff00", reverse=True))

    def setup(api) -> None:  # type: ignore[no-untyped-def]
        for s in (kw, base, rev):
            api.declare_setting(s)

    async with client(setup) as (api, d):
        v, b = await showing(api, d, "keyword rev label")
        api.in_scope(b).values.set(kw, Style(fg="#0000ff", inherit=("t-base",)))
        layer = api.decoration_layer(b, "hl")
        layer.replace(
            [Span(R(0, 0, 0, 7), "t-kw"), Span(R(0, 8, 0, 11), "t-rev"), Span(R(0, 12, 0, 17), "owner-label")],
            version=b.version,
        )
        frame = await d.refresh()
        line = line_at(view_frame(frame, v.id), 0)
        assert style_at(frame, line, 0) == ResolvedStyle("#0000ff", "#000001", bold=True)
        assert style_at(frame, line, 8) == ResolvedStyle(BG, "#00ff00")
        assert style_at(frame, line, 12) == DEFAULT  # owner-label is the core's alone


@async_test
async def test_higher_priority_span_wins() -> None:
    red, blue = cs.face("t-red", Style(fg="#ff0000")), cs.face("t-blue", Style(fg="#0000ff"))

    def setup(api) -> None:  # type: ignore[no-untyped-def]
        api.declare_setting(red)
        api.declare_setting(blue)

    async with client(setup) as (api, d):
        v, b = await showing(api, d, "abcd")
        api.decoration_layer(b, "hi", priority=2).replace([Span(R(0, 0, 0, 2), "t-blue")], version=b.version)
        api.decoration_layer(b, "lo", priority=1).replace([Span(R(0, 0, 0, 4), "t-red")], version=b.version)
        frame = await d.refresh()
        line = line_at(view_frame(frame, v.id), 0)
        assert [s.fg for _, s in styled(frame, line)] == ["#0000ff", "#ff0000"]


@async_test
async def test_owner_label_face_cannot_be_made_invisible() -> None:
    async with client(lambda api: api.values.set(cs.FACE_OWNER_LABEL, Style(fg="#000000", bg="#000000"))) as (api, d):
        agent = api.child("agent", label="Agent")
        with agent.acting():
            b = api.buffers.create("agent-buffer", text="x")
        view(api).show(b)
        frame = await d.refresh()
        ml = view_frame(frame, view(api).id).mode_line
        assert ml is not None and ml[0].text.strip() == "Agent"
        label = frame.styles[ml[0].style]
        assert label.fg != label.bg


# --- Selections and cursors ----------------------------------------------------------------


@async_test
async def test_selections_and_secondary_cursors_are_drawn() -> None:
    async with client(lambda api: api.values.set(cs.FACE_CURSOR_SECONDARY, Style(bg="#123456"))) as (api, d):
        v, _ = await showing(api, d, "abcdef\nxyz")
        v.select(SelectionSet.of([Selection(P(0, 1), P(0, 3)), Selection(P(1, 1), P(1, 1))], primary=0))
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        first, second = line_at(vf, 0), line_at(vf, 1)
        assert [style_at(frame, first, c) for c in range(4)] == [DEFAULT, SELECTED, SELECTED, DEFAULT]
        assert style_at(frame, second, 1) == ResolvedStyle(FG, "#123456")
        assert frame.cursor is not None
        assert (frame.cursor.row, frame.cursor.col) == (vf.area.top, 3)


@async_test
async def test_cursor_shape_comes_from_the_setting() -> None:
    async with client(lambda api: api.values.set(cs.CURSOR_SHAPE, "bar")) as (_, d):
        assert d.frame is not None and d.frame.cursor is not None
        assert d.frame.cursor.shape is CursorShape.BAR


@async_test
async def test_cursor_shape_follows_the_active_views_key_state() -> None:
    def setup(api) -> None:  # type: ignore[no-untyped-def]
        api.values.set(cs.CURSOR_SHAPE_BY_STATE, {"insert": "bar", "replace": "underline"})

    async with client(setup) as (api, d):
        v = view(api)
        v.set_key_state(KeyState("insert"))
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.shape is CursorShape.BAR
        v.set_key_state(KeyState("normal"))
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.shape is CursorShape.BLOCK


@async_test
async def test_block_within_draws_the_block_on_the_last_selected_character() -> None:
    def setup(api) -> None:  # type: ignore[no-untyped-def]
        api.values.set(cs.CURSOR_SHAPE_BY_STATE, {"visual": "block-within"})

    async with client(setup) as (api, d):
        v, vf = await showing(api, d, "abcdef")
        v.set_key_state(KeyState("visual"))
        v.select(SelectionSet((Selection(P(0, 1), P(0, 4)),)))
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.shape is CursorShape.BLOCK
        assert frame.cursor.col == view_frame(frame, v.id).area.left + 3  # on "d", the last selected
        v.select(SelectionSet((Selection(P(0, 4), P(0, 1)),)))
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.col == view_frame(frame, v.id).area.left + 1


@async_test
async def test_default_mode_line_shows_the_key_state() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "")
        v.set_key_state(KeyState("normal"))
        frame = await d.refresh()
        ml = view_frame(frame, v.id).mode_line
        assert ml is not None and "".join(r.text for r in ml).strip() == "<normal> t  (Text)"


@async_test
async def test_the_newest_labelled_transient_is_shown_with_its_owner_label_on_any_mode_line() -> None:
    def mode_line(v):  # type: ignore[no-untyped-def]
        return (StyledRun("custom"),)

    async with client(lambda api: api.values.set(cs.MODE_LINE, mode_line)) as (api, d):
        c = api.active_client()
        assert c is not None
        helper = api.child("helper", label="Helper")
        with helper.acting():
            c.keyboard.transient(KeyBind("a", cmd("x")), label="isearch")
        c.keyboard.transient(KeyBind("b", cmd("y")))  # unlabelled: the labelled one still shows
        frame = await d.refresh()
        ml = view_frame(frame, view(api).id).mode_line
        assert ml is not None and "".join(r.text for r in ml) == " Helper  [isearch] custom"
        assert frame.styles[ml[0].style] != frame.styles[ml[-1].style]  # the owner label's own face


# --- text layout ----------------------------------------------------------------------------


@async_test
async def test_tabs_expand_to_the_tab_width() -> None:
    async with client() as (api, d):
        v, b = await showing(api, d, "a\tb")
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == "a       b"
        api.in_scope(b).values.set(cs.TAB_WIDTH, 4)
        v.select(SelectionSet.cursor(P(0, 2)))
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == "a   b"
        assert frame.cursor is not None and frame.cursor.col == 4


@async_test
async def test_wide_characters_take_two_cells_and_are_cut_to_spaces() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "中文abc")
        v.select(SelectionSet.cursor(P(0, 2)))
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.col == 4
        v.scroll_to(0, left_col=1)
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == " 文abc"
        assert frame.cursor is not None and frame.cursor.col == 3


@async_test
async def test_lines_are_clipped_to_the_visible_columns() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "".join(chr(ord("a") + i % 26) for i in range(200)))
        frame = await d.refresh()
        assert len(text(line_at(view_frame(frame, v.id), 0))) == v.width == 80
        v.scroll_to(0, left_col=150)
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == "".join(chr(ord("a") + i % 26) for i in range(150, 200))


@async_test
async def test_unsafe_characters_are_rendered_in_the_unsafe_face() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "a\x1bb‮c")
        v.select(SelectionSet.cursor(P(0, 4)))
        frame = await d.refresh()
        line = line_at(view_frame(frame, v.id), 0)
        assert text(line) == "a^[b<U+202E>c"
        assert style_at(frame, line, 1) == REVERSED and style_at(frame, line, 4) == REVERSED
        assert style_at(frame, line, 0) == style_at(frame, line, 3) == DEFAULT
        assert frame.cursor is not None and frame.cursor.col == 12  # geometry follows what is drawn


@pytest.mark.security
@async_test
async def test_unsafe_markers_stand_out_wherever_they_are_drawn() -> None:
    def mode_line(v):  # type: ignore[no-untyped-def]
        return (StyledRun("ml\x1b"),)

    async with client(lambda api: api.values.set(cs.MODE_LINE, mode_line)) as (api, d):
        v, _ = await showing(api, d, "a\x1bb")
        v.select(SelectionSet((Selection(P(0, 0), P(0, 3)),)))
        frame = await d.refresh()
        ml = view_frame(frame, v.id).mode_line
        assert ml is not None and [(r.text, frame.styles[r.style]) for r in ml] == [
            ("ml", SURFACE),
            ("^[", ResolvedStyle(SURFACE.bg, FG)),
        ]  # unsafe reverses over the mode line
        line = line_at(view_frame(frame, v.id), 0)
        assert style_at(frame, line, 0) == SELECTED
        assert style_at(frame, line, 1) == ResolvedStyle(SELECTED.bg, FG)  # selected and unsafe: not hidden
        api.values.set(cs.FACE_UNSAFE, Style(fg=FG, bg=FG))  # a face that would hide the marker
        frame = await d.refresh()
        unsafe = style_at(frame, line_at(view_frame(frame, v.id), 0), 1)
        assert unsafe.fg != unsafe.bg and unsafe != style_at(frame, line_at(view_frame(frame, v.id), 0), 0)


# --- Decorations ------------------------------------------------------------------------------


@async_test
async def test_virtual_text_inline_and_at_end_of_line() -> None:
    async with client() as (api, d):
        v, b = await showing(api, d, "ab")
        api.decoration_layer(b, "lo", priority=1).replace(
            [VirtualText(P(0, 1), (StyledRun("L"),)), VirtualText(P(0, 0), (StyledRun("E"),), Placement.END_OF_LINE)],
            version=b.version,
        )
        api.decoration_layer(b, "hi", priority=2).replace(
            [VirtualText(P(0, 1), (StyledRun("H\x1b"),))], version=b.version
        )
        v.select(SelectionSet.cursor(P(0, 1)))
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == "aH^[LbE"
        assert frame.cursor is not None and frame.cursor.col == 5  # the cursor skips Virtual Text


@async_test
async def test_cursor_line_only_drawn_on_cursor_line_per_view() -> None:
    async with client() as (api, d):
        v, b = await showing(api, d, "ab\ncd")
        other = d_layout(api).split(v, Direction.RIGHT, focus=False)
        other.show(b)
        api.decoration_layer(b, "diag", priority=1).replace(
            [VirtualText(P(0, 0), (StyledRun("E"),), Placement.END_OF_LINE, cursor_line_only=True),
             VirtualText(P(1, 0), (StyledRun("A"),), Placement.END_OF_LINE)],
            version=b.version,
        )
        v.select(SelectionSet.cursor(P(0, 1)))
        other.select(SelectionSet.cursor(P(1, 0)))
        frame = await d.refresh()
        assert [text(line_at(view_frame(frame, v.id), n)) for n in range(2)] == ["abE", "cdA"]
        assert [text(line_at(view_frame(frame, other.id), n)) for n in range(2)] == ["ab", "cdA"]
        v.select(SelectionSet.cursor(P(1, 1)))
        frame = await d.refresh()
        assert text(line_at(view_frame(frame, v.id), 0)) == "ab"


@async_test
async def test_gutter_has_a_column_per_layer() -> None:
    async with client() as (api, d):
        v, b = await showing(api, d, "x\ny\nz")
        api.decoration_layer(b, "numbers", priority=1).replace(
            [GutterMark(0, StyledRun("1")), GutterMark(1, StyledRun("10"))], version=b.version
        )
        api.decoration_layer(b, "changes", priority=2).replace([GutterMark(0, StyledRun("*"))], version=b.version)
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert vf.gutter_width == 3
        assert [gutter(line_at(vf, n)) for n in range(3)] == ["1 *", "10 ", "   "]
        assert v.width == 77
        assert frame.cursor is not None and frame.cursor.col == 3


@async_test
async def test_view_decorators_see_the_visible_lines() -> None:
    calls: list[tuple[int, int]] = []
    hl = cs.face("t-hl", Style(fg="#abcdef"))

    def decorate(v, first: int, last: int):  # type: ignore[no-untyped-def]
        calls.append((first, last))
        return [Span(R(n, 0, n, 1), "t-hl") for n in range(first, last + 1)] + [EmbedBlock(first, "e1", 3)]

    def setup(api) -> None:  # type: ignore[no-untyped-def]
        api.declare_setting(hl)
        api.view_decorator(decorate)

    async with client(setup) as (api, d):
        v, _ = await showing(api, d, "\n".join(f"line {n}" for n in range(100)))
        v.scroll_to(10)
        frame = await d.refresh()
        assert calls[-1] == (10, 10 + v.height - 1)
        vf = view_frame(frame, v.id)
        assert style_at(frame, line_at(vf, 10), 0).fg == "#abcdef"
        assert [line.number for line in vf.lines][:2] == [10, 11]  # the EmbedBlock was ignored


@async_test
async def test_a_failing_view_decorator_is_removed() -> None:
    calls = []

    def broken(v, first: int, last: int):  # type: ignore[no-untyped-def]
        calls.append(1)
        raise RuntimeError("boom")

    async with client(lambda api: api.view_decorator(broken)) as (api, d):
        for _ in range(cs.EVENTS_MAX_FAILURES.default + 3):
            await d.refresh()
        assert len(calls) == cs.EVENTS_MAX_FAILURES.default


# --- mode lines, titles, separators ----------------------------------------------------------------


@async_test
async def test_default_mode_line_names_the_buffer() -> None:
    async with client() as (api, d):
        v, b = await showing(api, d, "")
        frame = await d.refresh()
        ml = view_frame(frame, v.id).mode_line
        assert ml is not None and "".join(r.text for r in ml).strip() == "t  (Text)"
        assert frame.styles[ml[0].style] == SURFACE  # the active View's mode-line face


@async_test
async def test_default_mode_line_names_the_effective_workspace_and_a_different_current_one(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from dataclasses import replace

    from kelpye.interfaces.hosts.location import Location
    from tests.unit.implementations.core.presentation_helpers import HELLO_EMBEDS
    from tests.unit.interfaces.harness import file

    for name in ("app", "lib"):
        (tmp_path / name / ".git").mkdir(parents=True)
    async with client(hello=replace(HELLO_EMBEDS, cwd=str(tmp_path / "app"))) as (api, d):
        v = view(api)

        async def mode_line() -> str:
            ml = view_frame(await d.refresh(), v.id).mode_line
            assert ml is not None
            return "".join(r.text for r in ml).strip()

        v.show(await api.buffers.open(file(tmp_path, "app/a.txt")))
        assert await mode_line() == "a.txt  (Text)  [app]"
        lib = await api.buffers.open(file(tmp_path, "lib/b.txt"))
        v.show(lib)
        assert await mode_line() == "b.txt  (Text)  [lib ‹app›]"
        loose = await api.buffers.open(file(tmp_path, "loose/c.txt"), context=lib)
        v.show(loose)
        assert await mode_line() == "c.txt  (Text)  [~lib ‹app›]"  # adopted
        api.active_client().set_workspace(await api.workspaces.open(Location.parse((tmp_path / "lib").as_uri())))

        def drawn() -> bool:  # a Frame pushed for CurrentWorkspaceChanged, no input needed
            ml = view_frame(d.frame, v.id).mode_line if d.frame is not None else None
            return ml is not None and "".join(r.text for r in ml).strip() == "c.txt  (Text)  [~lib]"

        await d.wait_for(drawn)


@async_test
async def test_mode_line_setting_draws_the_mode_line_without_the_owner_label_face() -> None:
    def mode_line(v):  # type: ignore[no-untyped-def]
        return (StyledRun("custom \x1b", ("owner-label",)),)

    async with client(lambda api: api.values.set(cs.MODE_LINE, mode_line)) as (api, d):
        frame = await d.refresh()
        ml = view_frame(frame, view(api).id).mode_line
        assert ml is not None and "".join(r.text for r in ml) == "custom ^["
        assert frame.styles[ml[0].style] == SURFACE  # mode-line, not owner-label


@async_test
async def test_a_failing_mode_line_falls_back_to_the_default() -> None:
    def mode_line(v):  # type: ignore[no-untyped-def]
        raise RuntimeError("boom")

    async with client(lambda api: api.values.set(cs.MODE_LINE, mode_line)) as (api, d):
        frame = await d.refresh()
        ml = view_frame(frame, view(api).id).mode_line
        assert ml is not None and view(api).buffer.name in "".join(r.text for r in ml)


@async_test
async def test_labelled_owners_view_starts_its_mode_line_with_the_label() -> None:
    async with client() as (api, d):
        agent = api.child("agent", label="Agent")
        b = api.buffers.create("plain", text="")
        with agent.acting():
            other = d_layout(api).open(b, focus=False)
        frame = await d.refresh()
        ml = view_frame(frame, other.id).mode_line
        assert ml is not None and ml[0].text == " Agent "
        assert ml[0].style != view_frame(frame, view(api).id).mode_line[0].style  # type: ignore[index]


def d_layout(api):  # type: ignore[no-untyped-def]
    c = api.active_client()
    assert c is not None
    return c.layout


@async_test
async def test_tabbed_container_draws_a_tab_row() -> None:
    async with client(lambda api: api.values.set(cs.VIEW_TITLE, lambda v: (StyledRun(v.buffer.name.upper()),))) as (
        api,
        d,
    ):
        v = view(api)
        b1 = api.buffers.create("one")
        b2 = api.buffers.create("two")
        v.show(b1)
        layout = d_layout(api)
        layout.open(b2, beside=v, side=Direction.RIGHT, focus=False)
        layout.set_mode(v, Mode.TABBED)
        frame = await d.refresh()
        assert [vf.view for vf in frame.views] == [v.id]
        tab_row = [b for b in frame.bars if b.area.top == 0]
        assert len(tab_row) == 1
        runs = tab_row[0].runs
        assert "".join(r.text for r in runs) == " ONE  TWO "
        assert frame.styles[runs[0].style] == SURFACE and frame.styles[runs[-1].style] == MUTED
        assert view_frame(frame, v.id).area.top == 1


@async_test
async def test_side_by_side_views_are_separated() -> None:
    async with client() as (api, d):
        v = view(api)
        other = d_layout(api).split(v, Direction.RIGHT, focus=False)
        frame = await d.refresh()
        a, b = view_frame(frame, v.id).area, view_frame(frame, other.id).area
        assert a.left + a.width + 1 == b.left and a.width + b.width + 1 == 80
        seps = [bar for bar in frame.bars if bar.area.left == a.left + a.width]
        assert len(seps) == a.height and all(
            bar_runs == "│" for bar_runs in ["".join(r.text for r in s.runs) for s in seps]
        )
        assert v.width == a.width


# --- floats ------------------------------------------------------------------------------------


@async_test
async def test_floats_are_sized_from_content_and_anchored() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "\n".join("x" * 10 for _ in range(30)))
        pop = api.buffers.create("pop", text="hello\nworld!!", listed=False)
        layout = d_layout(api)
        corner = layout.float(pop, AtCorner(Corner.TOP_RIGHT), max_width=40, max_height=10)
        frame = await d.refresh()
        floats = {vf.view: vf for vf in frame.floats}
        c = floats[corner.id].area
        assert (c.top, c.left, c.width, c.height) == (0, 73, 7, 2)
        assert [text(line) for line in floats[corner.id].lines] == ["hello", "world!!"]


@async_test
async def test_floats_use_the_gutters_of_the_frame_that_draws_them() -> None:
    # Gutters come from Decorations collected while the Frame is built; a
    # float's width must use that Frame's gutters.
    async with client() as (api, d):
        v, b = await showing(api, d, "\n".join("x" * 10 for _ in range(30)))
        pop = api.buffers.create("pop", text="hello\nworld!!", listed=False)
        layout = d_layout(api)
        await d.refresh()
        api.decoration_layer(b, "marks").replace([GutterMark(0, StyledRun("ab"))], version=b.version)
        api.decoration_layer(pop, "marks").replace([GutterMark(1, StyledRun("cd"))], version=pop.version)
        corner = layout.float(pop, AtCorner(Corner.TOP_RIGHT), max_width=40, max_height=10)
        frame = await d.refresh()
        floats = {vf.view: vf for vf in frame.floats}
        c = floats[corner.id]
        assert (c.area.left, c.area.width, c.gutter_width) == (71, 9, 2)
        assert [text(line) for line in c.lines] == ["hello", "world!!"]
        assert [gutter(line) for line in c.lines] == ["  ", "cd"]
        assert view_frame(frame, v.id).gutter_width == 2


@async_test
async def test_a_labelled_float_has_a_label_row() -> None:
    async with client() as (api, d):
        agent = api.child("agent", label="Agent")
        with agent.acting():
            pop = api.buffers.create("pop", text="hi", listed=False)
            f = d_layout(api).float(pop, AtCorner(Corner.TOP_LEFT), max_width=20, max_height=5)
        frame = await d.refresh()
        vf = view_frame(frame, f.id)
        assert vf.area.height == 2
        title, body = vf.lines[0], vf.lines[1]
        assert (title.row, title.number) == (0, -1) and text(title).startswith(" Agent ")
        assert (body.row, body.number, text(body)) == (1, 0, "hi")


# --- Pass-through -------------------------------------------------------------------------------


@async_test
async def test_pass_through_draws_a_row_outside_the_embed() -> None:
    async with client() as (api, d):
        v = view(api)
        other = d_layout(api).split(v, Direction.RIGHT, focus=False)
        page = api.embed(Page({"index.html": Asset(b"<p>", "text/html")}, "a page", keys=True))
        other.set_embed(page)
        c = api.active_client()
        assert c is not None
        c.keyboard.pass_through(EmbedInstance(page.id, other.id))
        frame = await d.refresh()
        assert frame.active == other.id
        assert frame.pass_through is not None and frame.pass_through.embed == page.id
        vf = view_frame(frame, other.id)
        row = [b for b in frame.bars if b.area.top == vf.area.top and b.area.left == vf.area.left]
        assert row and "C-g" in "".join(r.text for r in row[0].runs)
        assert vf.embeds[0].clip.top == vf.area.top + 1
        await d.press("C-g")
        assert d.frame is not None and d.frame.pass_through is None
        assert not any("C-g" in t for t in bar_texts(d.frame))


# --- grapheme clusters (ui/cells.py) ------------------------------------------------------


@async_test
async def test_clusters_take_their_cells_and_the_cursor_sits_at_a_cluster_start() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "é❤️x")
        v.select(SelectionSet.cursor(P(0, 4)))  # before x: é is 1 Cell and the heart 2
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert text(line_at(vf, 0)) == "é❤️x"
        assert frame.cursor is not None and frame.cursor.col == vf.area.left + 3
        v.select(SelectionSet.cursor(P(0, 3)))  # inside the heart's cluster
        frame = await d.refresh()
        assert frame.cursor is not None and frame.cursor.col == vf.area.left + 1


@async_test
async def test_a_selection_edge_inside_a_cluster_never_splits_it() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "aéb")
        v.select(SelectionSet.of([Selection(P(0, 2), P(0, 4))]))  # starts between e and its accent
        frame = await d.refresh()
        runs = line_at(view_frame(frame, v.id), 0).runs
        assert all("́" not in r.text or "é" in r.text for r in runs)


FAMILY = "\U0001f468‍\U0001f469‍\U0001f467"


@async_test
async def test_emoji_join_in_buffer_text_but_not_in_names() -> None:
    async with client() as (api, d):
        v = view(api)
        b = api.buffers.create(f"n{FAMILY}", text=f"{FAMILY}x")
        v.show(b)
        v.select(SelectionSet.cursor(P(0, 5)))
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert text(line_at(vf, 0)) == f"{FAMILY}x"
        assert frame.cursor is not None and frame.cursor.col == vf.area.left + 2
        assert vf.mode_line is not None
        assert "<U+200D>" in "".join(r.text for r in vf.mode_line)


# --- wrapping (ui.wrap) --------------------------------------------------------------------------


async def wrapping(api, d, body: str, wrap: Wrap = Wrap.WORD):  # type: ignore[no-untyped-def]
    """``body`` shown in the active View with ``ui.wrap`` on: its text is 79 cells wide beside the wrap column."""
    v, b = await showing(api, d, body)
    api.in_scope(v).values.set(cs.WRAP, wrap)
    return v, b


def rows_of(vf, number: int) -> list[str]:  # type: ignore[no-untyped-def]
    return [text(line) for line in vf.lines if line.number == number]


def cursor_cell(frame, vf) -> tuple[int, int]:  # type: ignore[no-untyped-def]
    """The cursor as (row, col) in ``vf``'s text, right of its gutter."""
    assert frame.cursor is not None
    return frame.cursor.row - vf.text.top, frame.cursor.col - vf.text.left - vf.gutter_width


@async_test
async def test_a_wrapped_line_is_drawn_as_rows_with_its_marks_on_each() -> None:
    async with client() as (api, d):
        v, b = await wrapping(api, d, "a" * 70 + " " + "b" * 20 + " c\nz")
        api.decoration_layer(b, "marks").replace([GutterMark(0, StyledRun("*"))], version=b.version)
        vf = view_frame(await d.refresh(), v.id)
        assert vf.gutter_width == 2
        assert rows_of(vf, 0) == ["a" * 70 + " ", "b" * 20 + " c"]
        assert [(line.number, gutter(line)) for line in vf.lines[:3]] == [(0, "* "), (0, "*\u21aa"), (1, "  ")]


@async_test
async def test_wrap_off_draws_one_clipped_row_and_no_wrap_column() -> None:
    async with client() as (api, d):
        v, _ = await showing(api, d, "a" * 100)
        vf = view_frame(await d.refresh(), v.id)
        assert vf.gutter_width == 0 and rows_of(vf, 0) == ["a" * 80]


@async_test
async def test_the_cursor_is_drawn_on_its_continuation_row() -> None:
    async with client() as (api, d):
        v, _ = await wrapping(api, d, "a" * 70 + " " + "b" * 20)
        v.select(SelectionSet.cursor(P(0, 75)))
        frame = await d.refresh()
        assert cursor_cell(frame, view_frame(frame, v.id)) == (1, 4)


@async_test
async def test_a_cursor_on_a_hanging_space_is_drawn_in_the_last_column() -> None:
    async with client() as (api, d):
        v, _ = await wrapping(api, d, "a" * 79 + " b")
        v.select(SelectionSet.cursor(P(0, 79)))
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert rows_of(vf, 0) == ["a" * 79, "b"]  # the space hangs past the edge, cut off
        assert cursor_cell(frame, vf) == (0, 78)


@async_test
async def test_end_of_line_virtual_text_is_clipped_to_the_last_row() -> None:
    async with client() as (api, d):
        v, b = await wrapping(api, d, "a" * 79 + " bb")
        api.decoration_layer(b, "eol").replace(
            [VirtualText(P(0, 0), (StyledRun("E" * 100),), Placement.END_OF_LINE)], version=b.version)
        vf = view_frame(await d.refresh(), v.id)
        assert rows_of(vf, 0) == ["a" * 79, "bb" + "E" * 77]


@async_test
async def test_inline_virtual_text_takes_cells_and_can_wrap_the_line() -> None:
    async with client() as (api, d):
        v, b = await wrapping(api, d, "a" * 75 + " bbb")  # 79 cells: one row without the Virtual Text
        api.decoration_layer(b, "vt").replace([VirtualText(P(0, 76), (StyledRun("X" * 7),))], version=b.version)
        v.select(SelectionSet.cursor(P(0, 77)))
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert rows_of(vf, 0) == ["a" * 75 + " ", "X" * 7 + "bbb"]
        assert cursor_cell(frame, vf) == (1, 8)


@async_test
async def test_an_at_position_float_sits_below_a_continuation_row() -> None:
    async with client() as (api, d):
        v, _ = await wrapping(api, d, "a" * 70 + " " + "b" * 20 + "\nz")
        pop = api.buffers.create("pop", text="hi", listed=False)
        f = d_layout(api).float(pop, AtPosition(v.id, P(0, 75)), max_width=10, max_height=3)
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        area = view_frame(frame, f.id).area
        assert (area.top, area.left) == (vf.text.top + 2, vf.text.left + vf.gutter_width + 4)


@async_test
async def test_a_floats_height_counts_its_wrapped_rows() -> None:
    async with client() as (api, d):
        await showing(api, d, "x")
        pop = api.buffers.create("pop", text="x" * 40, listed=False)
        f = d_layout(api).float(pop, AtCorner(Corner.TOP_LEFT), max_width=20, max_height=10)
        api.in_scope(f).values.set(cs.WRAP, Wrap.CHAR)
        vf = view_frame(await d.refresh(), f.id)
        assert (vf.area.width, vf.area.height, vf.gutter_width) == (20, 3, 1)
        assert rows_of(vf, 0) == ["x" * 19, "x" * 19, "x" * 2]


@async_test
async def test_narrowing_a_wrapping_view_keeps_the_cursor_on_screen() -> None:
    async with client() as (api, d):
        v, _ = await wrapping(api, d, "\n".join("x" * 70 for _ in range(100)), Wrap.CHAR)
        v.select(SelectionSet.cursor(P(v.height - 1, 0)))
        await d.refresh()
        assert v.top_line == 0
        d_layout(api).split(v, Direction.RIGHT, focus=False)  # each line now takes two rows
        frame = await d.refresh()
        assert v.top_line > 0 and frame.cursor is not None
        assert view_frame(frame, v.id).lines[-1].number == v.selections.main.head.line
