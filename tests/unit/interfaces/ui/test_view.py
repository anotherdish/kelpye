"""View (ui/view.py): Selections, scrolling, showing Buffers and Embeds,
and the first View of a Client (ui/client.py ``Core.attach``).
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.config.scope import ScopeKind, ScopeRef
from kelpye.interfaces.runtime.events import KeyStateChanged, SelectionChanged, ViewCreated, ViewFocused
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.embed import Asset, Page
from tests.unit.interfaces.harness import async_test, core, edit, logged, view
from tests.unit.interfaces.ui.ui_helpers import agent, client, start_prompt
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.core_settings import WRAP
from kelpye.interfaces.ui.view import Wrap

INSERT = KeyState("insert")
NORMAL = KeyState("normal")
OPERATOR_PENDING = KeyState("operator-pending")


def P(line: int, col: int) -> Position:
    return Position(line, col)


def cursor(line: int, col: int) -> SelectionSet:
    return SelectionSet((Selection(P(line, col), P(line, col)),))


def page() -> Page:
    return Page(files={"index.html": Asset(b"<p>hi</p>", "text/html")}, alt="page")


# --- the first View ---------------------------------------------------------------


@async_test
async def test_first_view_shows_a_new_scratch_buffer():
    async with core() as (api, _):
        v = view(api)
        assert v.buffer.name == "*scratch*"
        assert v.buffer.owner is None
        assert [x.id for x in client(api).layout.views()] == [v.id]


@async_test
async def test_first_view_publishes_created_and_focused():
    async with core() as (api, _):
        v = view(api)
        assert [r.event.view for r in logged(api, ViewCreated)] == [v.id]
        assert [r.event.view for r in logged(api, ViewFocused)] == [v.id]


@async_test
async def test_tree_view_is_not_a_prompt_view():
    async with core() as (api, _):
        assert view(api).prompt is False


@async_test
async def test_scope_is_the_view_then_its_buffers_scope():
    async with core() as (api, _):
        v = view(api)
        assert v.scope == (ScopeRef(ScopeKind.VIEW, v.id), *v.buffer.scope)


@async_test
async def test_frame_shows_the_buffer_text():
    async with core() as (api, d):
        v = view(api)
        edit(v.buffer, P(0, 0), "hello\nworld")
        await d.press("C-c z")  # any input, to wait for a Frame after the edit
        assert d.lines(v.id)[:2] == ["hello", "world"]


# --- Selections -------------------------------------------------------------------


@async_test
async def test_select_stores_selections():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "abc")
        v.select(cursor(0, 2))
        assert v.selections == cursor(0, 2)


@async_test
async def test_select_clamps_into_the_text():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "abc")
        v.select(cursor(0, 99))
        assert v.selections.main.head == P(0, 3)


@async_test
async def test_select_publishes_selection_changed_only_when_changed():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "abc")
        v.select(cursor(0, 1))
        v.select(cursor(0, 1))
        changes = [r.event for r in logged(api, SelectionChanged) if r.event.view == v.id]
        assert [c.selections for c in changes] == [cursor(0, 1)]


@async_test
async def test_edits_move_selections_without_selection_changed():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "abc")
        v.select(cursor(0, 1))
        before = len(logged(api, SelectionChanged))
        edit(v.buffer, P(0, 0), "xx")
        assert v.selections == cursor(0, 3)
        assert len(logged(api, SelectionChanged)) == before


# --- scrolling --------------------------------------------------------------------


@async_test
async def test_scroll_to_sets_top_line_and_left_col():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "\n".join("x" * 200 for _ in range(100)))
        v.scroll_to(10, 5)
        assert (v.top_line, v.left_col, v.top_row) == (10, 5, 0)


@async_test
async def test_scroll_to_clamps_line_into_the_buffer():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "a\nb\nc")
        v.scroll_to(100)
        assert v.top_line == 2


@async_test
async def test_scroll_to_without_left_col_keeps_it():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "\n".join("x" * 200 for _ in range(100)))
        v.scroll_to(0, 7)
        v.scroll_to(20)
        assert v.left_col == 7


@async_test
async def test_reveal_makes_a_position_visible():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "\n".join("x" * 300 for _ in range(200)))
        v.reveal(P(150, 250))
        assert v.top_line <= 150 < v.top_line + v.height
        assert v.left_col <= 250 < v.left_col + v.width


@async_test
async def test_reveal_of_a_visible_position_does_not_scroll():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "\n".join("x" for _ in range(200)))
        v.scroll_to(50)
        v.reveal(P(51, 0))
        assert (v.top_line, v.left_col) == (50, 0)


# --- wrapping ---------------------------------------------------------------------


def wrapped(api):  # type: ignore[no-untyped-def]
    """A View with ``ui.wrap`` word showing "top", a line of three rows, and "a", "b", "c"."""
    v = view(api)
    api.in_scope(v).values.set(WRAP, Wrap.WORD)
    long = " ".join(["word"] * (v.width // 5 * 2 + 1))
    edit(v.buffer, P(0, 0), "\n".join(["top", long, "a", "b", "c"]))
    assert v.line_layout(1).rows == 3
    return v


@async_test
async def test_line_layout_follows_ui_wrap():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "x " * v.width * 2)
        assert v.line_layout(0).rows == 1
        api.in_scope(v).values.set(WRAP, Wrap.CHAR)
        assert v.line_layout(0).rows == 4
        assert v.line_layout(0).span(1) == (v.width, 2 * v.width)


@async_test
async def test_visible_rows_are_each_text_row_drawn():
    async with core() as (api, _):
        v = wrapped(api)
        lay = v.line_layout(1)
        rows = v.visible_rows()
        assert [(r.start.line, r.start.col, r.end.col) for r in rows[:5]] == [
            (0, 0, 3), *((1, *lay.span(k)) for k in range(3)), (2, 0, 1)]


@async_test
async def test_scroll_rows_steps_through_wrapped_rows_and_clamps():
    async with core() as (api, _):
        v = wrapped(api)
        assert v.scroll_rows(2) == 2 and (v.top_line, v.top_row) == (1, 1)
        assert v.scroll_rows(-3) == -2 and (v.top_line, v.top_row) == (0, 0)
        assert v.scroll_rows(100) == 6 and (v.top_line, v.top_row) == (4, 0)


@async_test
async def test_scroll_to_clamps_row_to_the_lines_rows():
    async with core() as (api, _):
        v = wrapped(api)
        v.scroll_to(1, row=99)
        assert v.top_row == 2
        v.scroll_to(0, row=99)
        assert v.top_row == 0


@async_test
async def test_reveal_shows_a_continuation_row_without_scrolling_horizontally():
    async with core() as (api, _):
        v = wrapped(api)
        v.scroll_to(1, row=2)
        col = v.line_layout(1).span(1)[0] + 3
        v.reveal(P(1, col))
        assert (v.top_line, v.top_row, v.left_col) == (1, 1, 0)


@async_test
async def test_reveal_walks_back_so_the_row_is_the_last_shown():
    async with core() as (api, _):
        v = view(api)
        api.in_scope(v).values.set(WRAP, Wrap.CHAR)
        edit(v.buffer, P(0, 0), "\n".join("x" * (v.width * 3) for _ in range(v.height)))
        v.reveal(P(10, v.width + 1))  # line 10's second row, row 31 from the start
        assert (v.top_line, v.top_row) == divmod(31 - (v.height - 1), 3)
        assert v.visible_rows()[-1].start == P(10, v.width)


@async_test
async def test_left_col_is_pinned_to_zero_while_wrapping():
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, P(0, 0), "x" * 300)
        v.scroll_to(0, 50)
        api.in_scope(v).values.set(WRAP, Wrap.WORD)
        assert v.left_col == 0
        v.scroll_to(0, 99)
        v.reveal(P(0, 299))
        api.in_scope(v).values.set(WRAP, Wrap.OFF)
        assert v.left_col == 50


@async_test
async def test_position_at_reads_a_continuation_row():
    from kelpye.implementations.core.geometry import layouter, position_at, walk

    async with core() as (api, _):
        v = wrapped(api)
        lay = layouter(v, v.width)
        rows = walk(v, {}, v.height, lay)
        assert position_at(v, rows, lay, 2, 2) == P(1, lay(1).span(1)[0] + 2)
        assert position_at(v, rows, lay, v.height + 5, 0) == v.buffer.text.clamp(P(5, 0))


# --- show -----------------------------------------------------------------------


@async_test
async def test_show_switches_buffer_with_cursor_at_start():
    async with core() as (api, _):
        v = view(api)
        other = api.buffers.create("other", text="hello")
        v.show(other)
        assert v.buffer.id == other.id
        assert v.selections == cursor(0, 0)


@async_test
async def test_show_restores_where_this_view_left_a_buffer():
    async with core() as (api, _):
        v = view(api)
        first = v.buffer
        edit(first, P(0, 0), "abcdef")
        v.select(cursor(0, 4))
        v.show(api.buffers.create("other"))
        v.show(first)
        assert v.selections == cursor(0, 4)


@async_test
async def test_show_removes_the_embed():
    async with core() as (api, _):
        v = view(api)
        v.set_embed(api.embed(page()))
        v.show(api.buffers.create("other"))
        assert v.embed is None


@async_test
async def test_show_of_a_closed_buffer_raises():
    async with core() as (api, _):
        b = api.buffers.create("gone")
        api.buffers.close(b)
        with pytest.raises(ValueError):
            view(api).show(b)


# --- Embeds ---------------------------------------------------------------------


@async_test
async def test_set_embed_and_remove_it():
    async with core() as (api, _):
        v = view(api)
        e = api.embed(page())
        v.set_embed(e)
        assert v.embed is not None and v.embed.id == e.id
        v.set_embed(None)
        assert v.embed is None


@async_test
async def test_embed_is_removed_when_its_owner_goes_away():
    async with core() as (api, _):
        v = view(api)
        owner = api.child("viewer")
        v.set_embed(owner.embed(page()))
        owner.close()
        assert v.embed is None


@async_test
async def test_set_embed_on_the_prompt_view_raises():
    async with core() as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        prompt_view = client(api).prompt.active.view
        with pytest.raises(ValueError):
            prompt_view.set_embed(api.embed(page()))
        client(api).prompt.cancel()
        assert await task is None


@async_test
async def test_labelled_actor_may_cover_a_view_it_opened():
    async with core() as (api, _):
        a = agent(api)
        with a.acting():
            own = client(api).layout.open(api.buffers.create("*agent*"), focus=False)
            e = a.embed(page())
            own.set_embed(e)
        assert own.embed is not None and own.embed.id == e.id


# --- Key State ---------------------------------------------------------------------


@async_test
async def test_set_key_state_publishes_once_per_change():
    async with core() as (api, _):
        v = view(api)
        assert v.key_state is None
        v.set_key_state(NORMAL)
        v.set_key_state(NORMAL)
        v.set_key_state(OPERATOR_PENDING)
        v.set_key_state(None)
        assert v.key_state is None
        changes = [(r.event.previous, r.event.state) for r in logged(api, KeyStateChanged)]
        assert changes == [(None, NORMAL), (NORMAL, OPERATOR_PENDING), (OPERATOR_PENDING, None)]
        assert all(r.event.view == v.id for r in logged(api, KeyStateChanged))


@async_test
async def test_a_key_state_is_a_value_not_a_name():
    async with core() as (api, _):
        v = view(api)
        for bad in ("normal", 3):
            with pytest.raises(TypeError):
                v.set_key_state(bad)  # type: ignore[arg-type]
        assert v.key_state is None


@async_test
async def test_an_agent_may_set_a_key_state():
    async with core() as (api, _):
        session = api.child("session-1", label="Agent", agent_session=True)
        with session.acting():
            view(api).set_key_state(INSERT)
        [rec] = logged(api, KeyStateChanged)
        assert rec.source == "user:session-1"
