"""Decoration Layers: replace, query, mapping through edits and versions,
dropping rules, EmbedBlock checks (implementations/core/decorations.py).
"""

from __future__ import annotations

import pytest

from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range, TextEdit
from kelpye.interfaces.ui.decoration import EmbedBlock, GutterMark, Span, VirtualText
from kelpye.interfaces.ui.embed import Image
from kelpye.interfaces.ui.style import StyledRun
from tests.unit.implementations.core.presentation_helpers import client, line_at, png, view_frame
from tests.unit.interfaces.harness import async_test, core, view


def R(a: int, b: int, c: int, d: int) -> Range:
    return Range(P(a, b), P(c, d))


def put(buffer, start: P, end: P, text: str) -> None:  # type: ignore[no-untyped-def]
    buffer.apply([TextEdit(Range(start, end), text)])


MARK = StyledRun("*")


@async_test
async def test_replace_and_query() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="one\ntwo\nthree")
        layer = api.decoration_layer(b, "l", priority=3)
        assert (layer.name, layer.priority) == ("l", 3)
        decorations = [GutterMark(2, MARK), Span(R(0, 1, 0, 2), "x"), VirtualText(P(1, 1), (StyledRun("v"),))]
        assert layer.replace(decorations, version=b.version)
        assert layer.query(R(0, 0, 2, 0)) == [decorations[1], decorations[2], decorations[0]]
        assert layer.query(R(1, 0, 1, 3)) == [decorations[2]]
        assert layer.replace([GutterMark(0, MARK)], version=b.version, within=R(2, 0, 2, 0))
        assert layer.query(R(0, 0, 9, 0)) == [GutterMark(0, MARK), decorations[1], decorations[2]]


@async_test
async def test_decorations_move_with_edits() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="abc\ndef\nghi")
        layer = api.decoration_layer(b, "l")
        layer.replace([Span(R(1, 1, 1, 2), "x"), VirtualText(P(2, 1), ()), GutterMark(1, MARK)], version=b.version)
        put(b, P(0, 0), P(0, 0), "new\n")
        assert layer.query(R(0, 0, 9, 0)) == [GutterMark(2, MARK), Span(R(2, 1, 2, 2), "x"), VirtualText(P(3, 1), ())]


@async_test
async def test_replace_maps_positions_from_an_older_version() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="abc\ndef")
        version = b.version
        put(b, P(0, 0), P(0, 0), "x\ny\n")
        layer = api.decoration_layer(b, "l")
        assert layer.replace([Span(R(1, 0, 1, 3), "x")], version=version, within=R(1, 0, 1, 3))
        assert layer.query(R(0, 0, 9, 0)) == [Span(R(3, 0, 3, 3), "x")]


@async_test
async def test_replace_with_a_version_too_old_changes_nothing() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="")
        version = b.version
        layer = api.decoration_layer(b, "l")
        layer.replace([GutterMark(0, MARK)], version=version)
        for _ in range(1001):
            put(b, P(0, 0), P(0, 0), "x")
        assert layer.replace([], version=version) is False
        assert layer.query(R(0, 0, 0, 0)) == [GutterMark(0, MARK)]


@async_test
async def test_dropping_rules() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="aaaa\nbbbb\ncccc\ndddd\neeee")
        layer = api.decoration_layer(b, "l")
        span = Span(R(0, 1, 0, 3), "x")
        layer.replace(
            [
                span,
                VirtualText(P(1, 2), ()),
                VirtualText(P(1, 0), ()),
                GutterMark(2, MARK),
                GutterMark(3, MARK),
                GutterMark(4, MARK),
            ],
            version=b.version,
        )
        put(b, P(0, 1), P(0, 3), "")  # the Span's text is deleted
        put(b, P(1, 1), P(1, 3), "")  # spans the first VirtualText; the second is at the start
        put(b, P(2, 0), P(3, 0), "")  # line 2 killed
        put(b, P(2, 4), P(3, 0), "")  # line "eeee" joined onto "dddd"
        assert list(b.text.lines(0, 9)) == ["aa", "bb", "ddddeeee"]
        assert layer.query(R(0, 0, 9, 0)) == [VirtualText(P(1, 0), ()), GutterMark(2, MARK), GutterMark(2, MARK)]


@async_test
async def test_text_inserted_at_the_start_of_a_line_pushes_its_marks() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="a\nb")
        layer = api.decoration_layer(b, "l")
        layer.replace([GutterMark(1, MARK)], version=b.version)
        put(b, P(1, 0), P(1, 0), "x\n")
        assert layer.query(R(0, 0, 9, 0)) == [GutterMark(2, MARK)]
        put(b, P(2, 0), P(2, 1), "c")  # the line's content changes but the line stays
        assert layer.query(R(0, 0, 9, 0)) == [GutterMark(2, MARK)]


@async_test
async def test_embed_blocks_are_checked() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b", text="x")
        layer = api.decoration_layer(b, "l")
        mine = api.embed(Image(png(), "image/png", "dot"))
        theirs = api.child("other").embed(Image(png(), "image/png", "dot"))
        with pytest.raises(ValueError):
            layer.replace([EmbedBlock(0, mine.id, 0)], version=b.version)
        with pytest.raises(ValueError):
            layer.replace([EmbedBlock(0, mine.id, 1, cols=0)], version=b.version)
        with pytest.raises(ValueError):
            layer.replace([EmbedBlock(0, theirs.id, 1)], version=b.version)
        closed = api.embed(Image(png(), "image/png", "dot"))
        closed.close()
        with pytest.raises(ValueError):
            layer.replace([EmbedBlock(0, closed.id, 1)], version=b.version)
        with pytest.raises(TypeError):
            layer.replace(["not a decoration"], version=b.version)  # type: ignore[list-item]
        assert layer.replace([EmbedBlock(0, mine.id, 2)], version=b.version)
        mine.close()  # closing the Embed removes its blocks
        assert layer.query(R(0, 0, 0, 1)) == []


@async_test
async def test_a_view_layer_is_drawn_only_in_its_view() -> None:
    async with client() as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="x")
        v.show(b)
        c = api.active_client()
        assert c is not None
        other = c.layout.split(v, focus=False)
        api.decoration_layer(b, "l", view=other).replace([GutterMark(0, MARK)], version=b.version)
        frame = await d.refresh()
        assert view_frame(frame, other.id).gutter_width == 1
        assert view_frame(frame, v.id).gutter_width == 0
        assert line_at(view_frame(frame, other.id), 0).gutter[0].text == "*"
