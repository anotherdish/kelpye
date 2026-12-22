"""Terminal Embeds (ui/embed.py): a character grid the owner keeps current with
``TerminalEmbed.show``, drawn by the core into the lines of each View showing
it. Runs over the wire too.
"""

from __future__ import annotations

import asyncio
import dataclasses

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import CursorShape, ResolvedStyle, Resize
from kelpye.interfaces.ui.decoration import EmbedBlock
from kelpye.interfaces.ui.embed import (
    MAX_TERMINAL_STYLES,
    EmbedInstance,
    EmbedKind,
    TermColor,
    Terminal,
    TerminalEmbed,
    TerminalHandler,
    TermRow,
    TermScreen,
    TermSpan,
    TermStyle,
)
from kelpye.interfaces.hosts.host import PTY_MAX
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import Region, View
from tests.unit.interfaces.harness import HELLO, Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until


def row(text: str, cols: int, style: TermStyle = TermStyle()) -> TermRow:
    return (TermSpan(text.ljust(cols), style),)


def screen(lines: list[str], cols: int, **kw: object) -> TermScreen:
    return TermScreen(cols, tuple(row(t, cols) for t in lines), **kw)  # type: ignore[arg-type]


def placed(api: UserApi, handler: TerminalHandler | None = None) -> tuple[View, TerminalEmbed]:
    v = view(api)
    embed = api.embed(Terminal(alt="terminal"), handler)
    v.set_embed(embed)
    return v, embed


async def shown(d: Driver, v: View, *expected: str) -> list[str]:
    def ok() -> bool:
        vf = d.view_frame(v.id) if d.frame is not None else None
        return vf is not None and [ln.rstrip() for ln in d.lines(v.id)][: len(expected)] == list(expected)

    await until(ok)
    return d.lines(v.id)


def style_of(d: Driver, v: View, line: int, col: int) -> ResolvedStyle:
    assert d.frame is not None
    vf = d.view_frame(v.id)
    assert vf is not None
    at = 0
    for run in vf.lines[line].runs:
        if at <= col < at + len(run.text):
            return d.frame.styles[run.style]
        at += len(run.text)
    raise AssertionError(f"no cell at {line}:{col}")


class Sizes(TerminalHandler):
    def __init__(self) -> None:
        self.sizes: list[tuple[int, int]] = []

    def on_resize(self, cols: int, rows: int) -> None:
        self.sizes.append((cols, rows))


# --- value types -----------------------------------------------------------------


@pytest.mark.parametrize("color", [None, 0, 15, "#00ff7f"])
def test_terminal_colours(color: TermColor) -> None:
    TermStyle(fg=color, bg=color)


@pytest.mark.parametrize("color", [-1, 16, True, "#FFF", "#ABCDEF", "red", "#00ff7f00", 1.0])
def test_bad_terminal_colours_raise(color: object) -> None:
    with pytest.raises(ValueError):
        TermStyle(fg=color)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        TermStyle(bg=color)  # type: ignore[arg-type]


@pytest.mark.parametrize("cols,rows", [(0, 1), (1, 0), (PTY_MAX + 1, 1), (1, PTY_MAX + 1)])
def test_screen_size_outside_range_raises(cols: int, rows: int) -> None:
    with pytest.raises(ValueError):
        TermScreen(cols, tuple(row("", max(cols, 1)) for _ in range(rows)))


# --- drawing ---------------------------------------------------------------------


@async_test
async def test_the_screen_is_drawn_as_the_views_lines() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        term.show(screen(["$ ls", "a  b"], v.width))
        await shown(d, v, "$ ls", "a  b")


@async_test
async def test_the_newest_screen_wins() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        for i in range(50):
            term.show(screen([f"frame {i}"], v.width))
        await shown(d, v, "frame 49")


@async_test
async def test_ansi_colours_use_the_terminal_faces_and_hex_is_kept() -> None:
    def setup(api: UserApi) -> None:
        api.values.set(cs.FACE_TERMINAL_ANSI[1], Style(fg="#123456"))
        api.values.set(cs.FACE_TERMINAL_ANSI[4], Style(fg="#654321"))

    async with core(setup) as (api, d):
        assert d is not None
        v, term = placed(api)
        cols = v.width
        spans = (TermSpan("r", TermStyle(fg=1, bg=4)), TermSpan("h", TermStyle(fg="#abcdef", bold=True)),
                 TermSpan("l", TermStyle(link=True)), TermSpan(" " * (cols - 3)))
        term.show(TermScreen(cols, (spans,)))
        await shown(d, v, "rhl")
        r, h, ln = (style_of(d, v, 0, c) for c in range(3))
        assert (r.fg, r.bg) == ("#123456", "#654321")
        assert (h.fg, h.bold) == ("#abcdef", True)
        assert ln.underline


@async_test
async def test_reverse_swaps_colours() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        spans = (TermSpan("x", TermStyle(fg="#111111", bg="#222222", reverse=True)), TermSpan(" " * (v.width - 1)))
        term.show(TermScreen(v.width, (spans,)))
        await shown(d, v, "x")
        s = style_of(d, v, 0, 0)
        assert (s.fg, s.bg) == ("#222222", "#111111")


@async_test
async def test_a_smaller_screen_is_padded_and_a_larger_one_clipped() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        term.show(screen(["short"], 5))
        lines = await shown(d, v, "short")
        assert all(len(ln) <= v.width for ln in lines)
        wide = v.width + 10
        term.show(TermScreen(wide, tuple(row("y" * wide, wide) for _ in range(v.height + 5))))
        lines = await shown(d, v, "y" * v.width)
        assert len(lines) == v.height and all(ln == "y" * v.width for ln in lines)


@async_test
async def test_two_views_of_one_terminal_both_show_it() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        other = client(api).layout.split(v)
        other.set_embed(term)
        term.show(screen(["shared"], 6))
        await shown(d, v, "shared")
        await shown(d, other, "shared")


@pytest.mark.security
@async_test
async def test_unsafe_cells_are_replaced_without_shifting_columns() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        term.show(TermScreen(v.width, (row("a\x1b[2Jb\x9bc", v.width),)))
        [first, *_] = await shown(d, v, "a�[2Jb�c")
        assert first.index("c") == 7


@async_test
async def test_wide_characters_take_two_cells() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        term.show(TermScreen(v.width, ((TermSpan("日x"), TermSpan(" " * (v.width - 3))),)))
        await shown(d, v, "日x")


@async_test
async def test_styles_past_the_cap_use_the_base_face() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        cols, rows = 64, (MAX_TERMINAL_STYLES // 64) + 2
        colours = iter(range(1, cols * rows + 1))
        grid = tuple(tuple(TermSpan("x", TermStyle(fg=f"#{next(colours):06x}")) for _ in range(cols))
                     for _ in range(rows))
        term.show(TermScreen(cols, grid))
        await until(lambda: d.frame is not None and d.view_frame(v.id) is not None and len(d.lines(v.id)) > 0
                    and d.lines(v.id)[0].startswith("x"))
        assert d.frame is not None
        assert len(d.frame.styles) <= MAX_TERMINAL_STYLES + 64  # the cap plus the core's own faces


@async_test
async def test_the_cursor_and_its_shape_follow_the_screen() -> None:
    async with core() as (api, d):
        assert d is not None
        v, term = placed(api)
        term.show(screen(["$ "], v.width, cursor=(0, 2), cursor_shape=CursorShape.BAR))
        await until(lambda: d.frame is not None and d.frame.cursor is not None
                    and d.frame.cursor.shape == CursorShape.BAR)
        term.show(screen(["$ "], v.width, cursor=None))
        await until(lambda: d.frame is not None and d.frame.cursor is None)


# --- show validation ----------------------------------------------------------------


@async_test
async def test_show_rejects_rows_of_the_wrong_width_and_a_cursor_off_screen() -> None:
    async with core() as (api, _):
        _, term = placed(api)
        with pytest.raises(ValueError):
            term.show(TermScreen(5, ((TermSpan("abc"),),)))
        with pytest.raises(ValueError):
            term.show(TermScreen(5, ((TermSpan("abcdef"),),)))
        with pytest.raises(ValueError):
            term.show(TermScreen(2, ((TermSpan("日"),), (TermSpan("日x"),))))
        with pytest.raises(ValueError):
            term.show(screen(["ab"], 2, cursor=(1, 0)))
        with pytest.raises(ValueError):
            term.show(screen(["ab"], 2, cursor=(0, 3)))


@async_test
async def test_a_terminal_can_not_be_an_embed_block() -> None:
    async with core() as (api, _):
        v, term = placed(api)
        layer = api.decoration_layer(v.buffer, "t-blocks")
        with pytest.raises(ValueError):
            layer.replace([EmbedBlock(0, term.id, 3)], version=v.buffer.version)


@pytest.mark.security
@async_test
async def test_a_client_can_not_claim_to_draw_terminals() -> None:
    hello = dataclasses.replace(HELLO, embeds=frozenset({EmbedKind.IMAGE, EmbedKind.TERMINAL}))
    with pytest.raises(ValueError):
        async with core(hello=hello):
            pass


# --- size --------------------------------------------------------------------------


@async_test
async def test_on_resize_reports_the_views_text_area_when_first_shown() -> None:
    async with core() as (api, _):
        sizes = Sizes()
        v, _ = placed(api, sizes)
        await until(lambda: sizes.sizes == [(v.width, v.height)])


@async_test
async def test_on_resize_follows_the_most_recently_focused_view() -> None:
    async with core() as (api, _):
        sizes = Sizes()
        v, term = placed(api, sizes)
        layout = client(api).layout
        await until(lambda: len(sizes.sizes) >= 1)
        other = layout.split(v)
        other.set_embed(term)
        layout.focus(other)
        await until(lambda: sizes.sizes[-1] == (other.width, other.height))
        layout.focus(v)
        await until(lambda: sizes.sizes[-1] == (v.width, v.height))


@async_test
async def test_a_view_in_a_hidden_dock_never_sizes_the_terminal() -> None:
    async with core() as (api, _):
        sizes = Sizes()
        v, term = placed(api, sizes)
        layout = client(api).layout
        await until(lambda: len(sizes.sizes) >= 1)
        docked = layout.open(v.buffer, region=Region.BOTTOM)
        docked.set_embed(term)
        await until(lambda: sizes.sizes[-1] == (docked.width, docked.height))
        layout.set_dock_shown(Region.BOTTOM, False)
        await until(lambda: sizes.sizes[-1] == (v.width, v.height))
        assert all(c > 0 and r > 0 for c, r in sizes.sizes)


@async_test
async def test_on_resize_is_rate_limited_and_the_newest_size_wins() -> None:
    async with core() as (api, d):
        assert d is not None
        sizes = Sizes()
        v, _ = placed(api, sizes)
        await until(lambda: len(sizes.sizes) == 1)
        for w in range(60, 100):
            await d.send(Resize(w, 30, 8.0, 16.0))
        await until(lambda: sizes.sizes[-1] == (v.width, v.height))
        await asyncio.sleep(0.2)
        assert len(sizes.sizes) <= 6


# --- reading -----------------------------------------------------------------------


@async_test
async def test_read_embed_gives_the_screen_as_text() -> None:
    async with core() as (api, _):
        v, term = placed(api)
        term.show(screen(["$ ls  ", "a b", ""], 6))
        snap = await api.read_embed(EmbedInstance(term.id, v.id))
        assert (snap.kind, snap.alt, snap.text) == (EmbedKind.TERMINAL, "terminal", "$ ls\na b\n")
