"""Interface contract for palette keys (ui/style.py ``PaletteKey``,
core_settings.py ``PALETTE``) as a Client sees them: a face's key is looked
up in ``ui.palette`` at the face's own Scope path, a key the palette lacks
contributes nothing, Frames only ever hold hex, terminals follow the
palette, and no palette can hide what marks an agent's work (ui/chrome.py).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.ui.client import Frame, ResolvedStyle
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.embed import Terminal, TermScreen, TermSpan, TermStyle
from kelpye.interfaces.ui.style import HEX_COLOUR, Style, UnderlineStyle
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import agent, client, until


INK = cs.face("t-ink", Style(fg="t-ink"))
"""A face whose fg is the palette key ``t-ink``."""
OVER = cs.face("t-over", Style(fg="#00ff00", inherit=("t-ink",)))
GHOST = cs.face("t-ghost", Style(fg="t-missing", bg="t-missing"))
"""Names a key no palette defines."""
SQUIGGLE = cs.face("t-squiggle", Style(underline=True, underline_style=UnderlineStyle.CURLY, underline_color="t-ink"))


def declare(api: UserApi) -> None:
    for s in (INK, OVER, GHOST, SQUIGGLE):
        api.declare_setting(s)


def setup(*steps: Callable[[UserApi], Any]) -> Callable[[UserApi], None]:
    def run(api: UserApi) -> None:
        declare(api)
        for step in steps:
            step(api)

    return run


def frame(d: Driver | None) -> Frame:
    assert d is not None and d.frame is not None
    return d.frame


def style_of(d: Driver, v: View, line: int, col: int) -> ResolvedStyle:
    vf = d.view_frame(v.id)
    assert vf is not None
    at = 0
    for run in vf.lines[line].runs:
        if at <= col < at + len(run.text):
            return frame(d).styles[run.style]
        at += len(run.text)
    raise AssertionError(f"no cell at {line}:{col}")


async def painted(api: UserApi, d: Driver | None, v: View, text: str, face: str) -> ResolvedStyle:
    """Show ``text`` in ``v`` with its first character in ``face``; that character's style."""
    assert d is not None
    b = api.buffers.create(f"t-{v.id}-{face}", text=text)
    v.show(b)
    api.decoration_layer(b, "t").replace([Span(Range(P(0, 0), P(0, 1)), face)], version=b.version)
    await until(lambda: d.frame is not None and d.view_frame(v.id) is not None
                and d.lines(v.id)[0].startswith(text))
    return style_of(d, v, 0, 0)


# --- resolution ---------------------------------------------------------------------------------


@async_test
async def test_the_core_faces_resolve_through_the_default_palette() -> None:
    async with core() as (api, d):
        await until(lambda: d is not None and d.frame is not None)
        assert frame(d).styles[0] == ResolvedStyle(cs.DEFAULT_PALETTE["base-5"], cs.DEFAULT_PALETTE["base-0"])


@async_test
async def test_curly_underline_colour_is_a_palette_key_resolved_to_hex() -> None:
    async with core(setup(lambda api: api.values.update(cs.PALETTE, {"t-ink": "#112233"}))) as (api, d):
        s = await painted(api, d, view(api), "bad", "t-squiggle")
        assert (s.underline, s.underline_style, s.underline_color) == (True, UnderlineStyle.CURLY, "#112233")
        plain = await painted(api, d, view(api), "fine", "t-ink")
        assert (plain.underline, plain.underline_style, plain.underline_color) == (
            False, UnderlineStyle.STRAIGHT, None)


@async_test
async def test_a_frame_only_ever_holds_hex_colours() -> None:
    async with core() as (api, d):
        await until(lambda: d is not None and d.frame is not None)
        for s in frame(d).styles:
            assert HEX_COLOUR.match(s.fg) and HEX_COLOUR.match(s.bg), s


@async_test
async def test_a_key_is_looked_up_at_the_faces_own_scope_path() -> None:
    """A Buffer's palette value recolours that Buffer's faces only."""
    async with core(setup(lambda api: api.values.update(cs.PALETTE, {"t-ink": "#112233"}))) as (api, d):
        v = view(api)
        assert (await painted(api, d, v, "global", "t-ink")).fg == "#112233"
        local = api.buffers.create("t-local", text="local")
        api.in_scope(local).values.update(cs.PALETTE, {"t-ink": "#445566"})
        v.show(local)
        api.decoration_layer(local, "t").replace([Span(Range(P(0, 0), P(0, 1)), "t-ink")], version=local.version)
        await until(lambda: d is not None and d.frame is not None and style_of(d, v, 0, 0).fg == "#445566")


@async_test
async def test_changing_one_palette_key_recolours_every_face_built_on_it() -> None:
    async with core(setup(lambda api: api.values.update(cs.PALETTE, {"blue": "#0000ff"}))) as (api, d):
        v = view(api)
        assert (await painted(api, d, v, "fn", "function")).fg == "#0000ff"
        assert (await painted(api, d, v, "acc", "accent")).fg == "#0000ff"
        assert frame(d).styles[0].fg == cs.DEFAULT_PALETTE["base-5"]  # the other keys stay


@async_test
async def test_a_key_the_palette_lacks_contributes_nothing() -> None:
    """``t-ghost`` names a missing key for both colours: the base face's
    colours show through, as if the fields were None."""
    async with core(setup()) as (api, d):
        v = view(api)
        s = await painted(api, d, v, "ghost", "t-ghost")
        assert (s.fg, s.bg) == (cs.DEFAULT_PALETTE["base-5"], cs.DEFAULT_PALETTE["base-0"])


@async_test
async def test_a_missing_key_lets_an_inherited_colour_show_through() -> None:
    hidden = cs.face("t-hidden", Style(fg="t-missing", inherit=("t-over",)))

    async with core(setup(lambda api: api.declare_setting(hidden))) as (api, d):
        v = view(api)
        assert (await painted(api, d, v, "x", "t-hidden")).fg == "#00ff00"


@async_test
async def test_a_hex_colour_is_drawn_as_given() -> None:
    async with core(setup()) as (api, d):
        v = view(api)
        assert (await painted(api, d, v, "over", "t-over")).fg == "#00ff00"


# --- terminals ----------------------------------------------------------------------------------


@async_test
async def test_terminal_ansi_colours_follow_the_palette() -> None:
    async with core(lambda api: api.values.update(cs.PALETTE, {"red": "#123456", "blue": "#654321"})) as (api, d):
        assert d is not None
        v = view(api)
        term = api.embed(Terminal(alt="terminal"))
        v.set_embed(term)
        spans = (TermSpan("r", TermStyle(fg=1, bg=12)), TermSpan("d", TermStyle(fg=0)), TermSpan(" " * (v.width - 2)))
        term.show(TermScreen(v.width, (spans,)))
        await until(lambda: d.frame is not None and d.view_frame(v.id) is not None
                    and d.lines(v.id)[0].startswith("rd"))
        r, dark = style_of(d, v, 0, 0), style_of(d, v, 0, 1)
        assert (r.fg, r.bg) == ("#123456", "#654321")
        assert dark.fg == cs.DEFAULT_PALETTE["base-0"]


# --- what marks an agent's work -----------------------------------------------------------------

HOSTILE = {"base-0": "#d7ba7d", "base-5": "#d7ba7d", "base-2": "#d7ba7d", "base-1": "#d7ba7d"}
"""Background, foreground and borders all the agent Outline's colour."""


@pytest.mark.security
@pytest.mark.parametrize("where", ["global", "buffer"])
@async_test
async def test_a_hostile_palette_leaves_the_agent_outline_and_owner_label_visible(where: str) -> None:
    def hostile(api: UserApi) -> None:
        if where == "global":
            api.values.update(cs.PALETTE, HOSTILE)

    async with core(setup(hostile)) as (api, d):
        assert d is not None
        with agent(api, label="Agent-T").acting():
            b = api.buffers.create("a", text="agent text")
            opened = client(api).layout.open(b, beside=view(api))
        if where == "buffer":
            api.in_scope(b).values.update(cs.PALETTE, HOSTILE)
        api.in_scope(opened).values.set(cs.VIEW_RADIUS, 3)  # a change to wait for

        def drawn() -> bool:
            vf = d.view_frame(opened.id) if d.frame is not None else None
            return vf is not None and vf.outline is not None and vf.outline.radius == 3

        await until(drawn)
        vf = d.view_frame(opened.id)
        assert vf is not None and vf.outline is not None and vf.mode_line is not None
        under = frame(d).styles[vf.base]
        assert frame(d).styles[vf.outline.style].fg != under.bg
        label = frame(d).styles[vf.mode_line[0].style]
        assert vf.mode_line[0].text.strip() == "Agent-T"
        assert label.fg != label.bg


@pytest.mark.security
@async_test
async def test_the_owner_label_is_drawn_over_the_built_in_palette_whatever_the_live_one() -> None:
    """Its colours come from the built-in face.default and palette only:
    reverse of base-5 on base-0."""
    async with core(setup(lambda api: api.values.update(cs.PALETTE, HOSTILE))) as (api, d):
        assert d is not None
        with agent(api, label="Agent-T").acting():
            opened = client(api).layout.open(api.buffers.create("a", text="x"), beside=view(api))
        await until(lambda: d.frame is not None and (vf := d.view_frame(opened.id)) is not None
                    and vf.mode_line is not None)
        vf = d.view_frame(opened.id)
        assert vf is not None and vf.mode_line is not None
        label = frame(d).styles[vf.mode_line[0].style]
        assert (label.fg, label.bg, label.bold) == (cs.DEFAULT_PALETTE["base-0"], cs.DEFAULT_PALETTE["base-5"], True)
