"""``View.peek``: a Buffer drawn live in a View that doesn't show it."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.events import SelectionChanged, ViewCreated, ViewSwitched, ViewTypesChanged
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.runtime.terminal import Launch, LiveTerminal
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import EmbedBlock, Span
from kelpye.interfaces.ui.embed import Asset, EmbedKind, Page
from kelpye.interfaces.ui.view import AtCenter, View
from tests.unit.implementations.core.presentation_helpers import Recorder, client, text, view_frame
from tests.unit.interfaces.harness import async_test, edit, logged
from tests.unit.interfaces.ui.ui_helpers import agent, until
from tests.unit.interfaces.ui.ui_helpers import client as client_of


def pane(api: PluginApi, height: int = 4, width: int = 20) -> View:
    own = api.buffers.create("pane", text="own text", listed=False)
    return client_of(api).layout.float(own, AtCenter(), width=width, height=height)


async def drawn(rec: Recorder, v: View) -> list[str]:
    return [text(line).rstrip() for line in view_frame(await rec.refresh(), v.id).lines]


@async_test
async def test_it_draws_the_live_buffer_and_nothing_else_learns_of_it() -> None:
    async with client() as (api, rec):
        other = api.buffers.create("other", text="one\ntwo")
        api.buffers.create("newer")
        client_of(api).view.show(api.buffers.create("current"))
        v = pane(api)
        order, types, own = list(api.buffers.all()), v.types, v.buffer
        events: list[Any] = [logged(api, e) for e in (ViewCreated, ViewSwitched, ViewTypesChanged, SelectionChanged)]
        await rec.refresh()
        before = [len(e) for e in events]
        peek = v.peek(other)
        assert await drawn(rec, v) == ["one", "two"]
        edit(other, Position(0, 0), "live ")
        assert await drawn(rec, v) == ["live one", "two"]
        assert v.buffer is own and v.peeking is peek and peek.buffer is other
        assert list(api.buffers.all()) == order and v.types == types and [len(e) for e in events] == before
        peek.close()
        peek.close()
        assert await drawn(rec, v) == ["own text"] and v.peeking is None


@async_test
async def test_it_draws_decorators_and_only_this_views_layers() -> None:
    async with client() as (api, rec):
        other = api.buffers.create("other", text="one two")
        v = pane(api)
        api.view_decorator(lambda shown, a, b: [Span(Range(Position(0, 0), Position(0, 3)), "highlight")]
                           if shown.buffer is other else [])
        mine = api.decoration_layer(other, "mine", view=v)
        mine.replace([Span(Range(Position(0, 4), Position(0, 5)), "accent")], version=other.version)
        elsewhere = api.decoration_layer(other, "elsewhere", view=client_of(api).view)
        elsewhere.replace([Span(Range(Position(0, 5), Position(0, 6)), "accent")], version=other.version)
        v.peek(other)
        [line] = view_frame(await rec.refresh(), v.id).lines
        assert [r.text for r in line.runs] == ["one", " ", "t", "wo"]


@async_test
async def test_at_centres_a_position_and_scrolling_is_the_peeks_own() -> None:
    async with client() as (api, rec):
        other = api.buffers.create("other", text="\n".join(f"l{i}" for i in range(30)))
        v = pane(api)
        v.peek(other, at=Position(10, 0))
        assert await drawn(rec, v) == ["l8", "l9", "l10", "l11"]
        assert v.scroll_rows(3) == 3 and v.top_line == 0
        assert (await drawn(rec, v))[0] == "l11"
        assert v.scroll_rows(-100) == -11
        v.scroll_rows(100)
        api.buffers.close(other)
        assert await drawn(rec, v) == ["own text"]


@async_test
async def test_a_buffer_that_shrinks_keeps_drawing() -> None:
    async with client() as (api, rec):
        other = api.buffers.create("other", text="\n".join(f"l{i}" for i in range(30)))
        v = pane(api)
        v.peek(other, at=Position(29, 0))
        other.apply([TextEdit(Range(Position(2, 0), Position(29, 3)), "end")])
        assert (await drawn(rec, v))[-1] == "end"


ENDINGS: dict[str, Callable[[PluginApi, View, Buffer], object]] = {
    "show": lambda api, v, b: v.show(api.buffers.create("shown", listed=False)),
    "view": lambda api, v, b: client_of(api).layout.close(v),
    "own-buffer": lambda api, v, b: api.buffers.close(v.buffer),
    "peeked-buffer": lambda api, v, b: api.buffers.close(b),
    "another-peek": lambda api, v, b: v.peek(api.buffers.create("next")),
}


@pytest.mark.parametrize("end", ENDINGS.values(), ids=ENDINGS.keys())
def test_it_ends_with(end: Callable[[PluginApi, View, Buffer], object]) -> None:
    @async_test
    async def go() -> None:
        async with client() as (api, rec):
            other = api.buffers.create("other")
            v = pane(api)
            peek = v.peek(other)
            end(api, v, other)
            assert peek.closed and v.peeking is not peek
            await rec.refresh()

    go()


@async_test
async def test_it_ends_with_the_owner_that_asked() -> None:
    async with client() as (api, rec):
        other = api.buffers.create("other")
        v = pane(api)
        child = agent(api)
        with child.acting():
            peek = v.peek(other)
        child.close()
        assert peek.closed and v.peeking is None
        assert await drawn(rec, v) == ["own text"]


@pytest.mark.security
@async_test
async def test_a_buffer_that_may_hold_a_secret_is_refused() -> None:
    async with client() as (api, _):
        c = client_of(api)
        v = pane(api)
        prompt = next(b for b in api.buffers.all(unlisted=True) if b.name == "*prompt*")
        with pytest.raises(ValueError):
            v.peek(prompt)
        closed = api.buffers.create("closed")
        api.buffers.close(closed)
        with pytest.raises(ValueError):
            v.peek(closed)
        assert v.peeking is None and c.layout.floats() == [v]


@pytest.mark.security
@async_test
async def test_an_agents_buffer_keeps_its_label_and_a_page_runs_no_second_copy() -> None:
    async with client() as (api, rec):
        child = agent(api, label="Robot")
        with child.acting():
            made = api.buffers.create("made", text="hi")
        page = api.embed(Page({"i.html": Asset(b"<p>", "text/html")}, "page alt", "i.html", scripts=True))
        with_page = api.buffers.create("with page", text="above")
        layer = api.decoration_layer(with_page, "page")
        layer.replace([EmbedBlock(0, page.id, rows=1)], version=with_page.version)
        v = pane(api)
        v.peek(made)
        assert (await drawn(rec, v))[0].strip() == "Robot"
        v.peek(with_page)
        assert page.kind is EmbedKind.PAGE and await drawn(rec, v) == ["above", "page alt"]
        assert view_frame(await rec.refresh(), v.id).embeds == ()


# --- terminals ------------------------------------------------------------------------


async def terminal(api: UserApi, tmp_path: Path, code: str, size: tuple[int, int] = (30, 6)) -> LiveTerminal:
    program = (sys.executable, "-u", "-c", code + "\nprint('t-ready'); input()\nprint('t-more'); input()")
    t = await api.terminals.start(Launch(program, Location(LOCAL, tmp_path)), name="t", size=size)
    await until(lambda: t.reader is not None and "t-ready" in t.reader.text(scrollback=True))
    return t


@async_test
async def test_a_terminal_shows_its_last_rows_live_and_keeps_its_size(tmp_path: Path) -> None:
    async with client() as (api, rec):
        t = await terminal(api, tmp_path, "print('x' * 25 + 'cut'); print('b')", size=(30, 12))
        v = pane(api, height=3)
        v.peek(t.buffer)
        assert await drawn(rec, v) == ["x" * 20, "b", "t-ready"]  # blank rows below left out, clipped on the right
        t.send(b"\r")
        await until(lambda: t.reader is not None and "t-more" in t.reader.text(scrollback=True))
        t.screen()
        assert "t-more" in await drawn(rec, v)
        await rec.refresh()
        assert t.size == (30, 12) and t.snapshot is None and str(t.buffer.text) == ""


@async_test
async def test_a_terminal_scrolls_through_its_scrollback_and_back_to_live(tmp_path: Path) -> None:
    async with client() as (api, rec):
        t = await terminal(api, tmp_path, "for i in range(20): print(f'\\x1b[31ml{i}\\x1b[0m')")
        v = pane(api, height=3)
        v.peek(t.buffer)
        assert await drawn(rec, v) == ["l18", "l19", "t-ready"]
        assert v.scroll_rows(-2) == -2
        assert await drawn(rec, v) == ["l16", "l17", "l18"]
        assert v.scroll_rows(-7) == -7
        frame = await rec.refresh()
        lines = view_frame(frame, v.id).lines
        assert [text(line).rstrip() for line in lines] == ["l9", "l10", "l11"]
        plain = next(line for line in lines).runs[-1].style
        assert lines[0].runs[0].style != plain, "scrollback keeps its colours"
        t.send(b"\r")
        await until(lambda: t.reader is not None and "t-more" in t.reader.text(scrollback=True))
        assert await drawn(rec, v) == ["l9", "l10", "l11"], "output doesn't move it"
        assert v.scroll_rows(-100) == -9 and v.scroll_rows(-1) == 0
        v.scroll_rows(100)
        t.screen()
        assert "t-more" in await drawn(rec, v)
        assert t.snapshot is None and str(t.buffer.text) == ""


@async_test
async def test_a_terminals_text_is_drawn_at_a_position(tmp_path: Path) -> None:
    async with client() as (api, rec):
        t = await terminal(api, tmp_path, "print('t-old')")
        t.take_snapshot()
        t.send(b"\r")
        await until(lambda: t.reader is not None and "t-more" in t.reader.text(scrollback=True))
        v = pane(api, height=6)
        v.peek(t.buffer, at=Position(0, 0))
        shown = await drawn(rec, v)
        assert shown[0] == "t-old" and "t-more" not in shown


@async_test
async def test_a_terminal_on_screen_keeps_the_size_of_its_view(tmp_path: Path) -> None:
    async with client() as (api, rec):
        t = await terminal(api, tmp_path, "")
        main = client_of(api).view
        main.show(t.buffer)
        await until(lambda: t.size == (main.width, main.height))
        size = t.size
        v = pane(api)
        v.peek(t.buffer)
        await rec.refresh()
        assert t.size == size and main.buffer is t.buffer and main.embed is not None
