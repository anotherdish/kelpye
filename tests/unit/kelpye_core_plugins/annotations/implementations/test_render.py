"""Drawing: each Origin's labelled layer, the label setting, popups opened by
the cursor or ``annotations-show``, moving between annotations, hiding an
Origin and clearing."""

from __future__ import annotations

import asyncio
from pathlib import Path

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.cells import cell_width
from kelpye.interfaces.ui.decoration import GutterMark, Span, VirtualText
from kelpye_core_plugins.annotations.implementations.render import MAX_WIDTH, wrap_markdown
from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore
from kelpye_core_plugins.annotations.implementations.walkthrough import WRAP_CELLS
from kelpye_core_plugins.annotations.interfaces import (
    LABEL_TEXT,
    OUTLINE,
    POPUP_BUFFER,
    POPUP_ON_CURSOR,
    WALKTHROUGH,
    LabelText,
)
from kelpye_core_plugins.annotations.interfaces.commands import (
    annotations_clear,
    annotations_next,
    annotations_previous,
    annotations_show,
    annotations_toggle,
)
from kelpye_core_plugins.annotations.interfaces.service import Annotations, WalkthroughControl
from tests.unit.interfaces.harness import async_test, screen
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.helpers import ORIGIN, OTHER_ORIGIN, Env, draft, env, note, quote

EVERYTHING = Range(Position(0, 0), Position(10**6, 0))


def store(e: Env) -> AnnotationsStore:
    s = e.api.service(Annotations)
    assert isinstance(s, AnnotationsStore)
    return s


def layer(e: Env, owner: str = ORIGIN.owner) -> list[object]:
    s = store(e)
    return list(s.render.child(s.records[owner]).decoration_layer(e.buffer, "annotations").query(EVERYTHING))


def popup_text(e: Env) -> str | None:
    floats = client(e.api).layout.floats()
    shown = [f for f in floats if f.buffer.name.startswith(POPUP_BUFFER.removesuffix(".md"))]
    return str(shown[0].buffer.text) if shown else None


def move(e: Env, line: int, col: int = 0) -> None:
    e.view.select(SelectionSet.cursor(Position(line, col)))


@async_test
async def test_each_origin_draws_a_labelled_layer(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(label="ret"))
        await e.add(note(quote("class A")), origin=OTHER_ORIGIN)
        spans = [d for d in layer(e) if isinstance(d, Span)]
        assert [s.face for s in spans] == ["annotation"]
        assert any(isinstance(d, GutterMark) for d in layer(e))
        [label] = [d for d in layer(e) if isinstance(d, VirtualText)]
        assert "[agent:t#1] ret" in "".join(r.text for r in label.runs)
        assert len([d for d in layer(e, OTHER_ORIGIN.owner) if isinstance(d, Span)]) == 1
        await e.settle()
        assert "[agent:t#1] ret" in screen(e.d)


@async_test
async def test_label_text_setting(tmp_path: Path) -> None:
    def none(api: UserApi) -> None:
        api.values.set(LABEL_TEXT, LabelText.NONE)

    async with env(tmp_path, none) as e:
        await e.add(note(label="ret"))
        assert not any(isinstance(d, VirtualText) for d in layer(e))
        e.api.values.set(LABEL_TEXT, LabelText.CURRENT_LINE)
        await asyncio.sleep(0.05)
        [label] = [d for d in layer(e) if isinstance(d, VirtualText)]
        assert label.cursor_line_only


@async_test
async def test_the_cursor_entering_opens_the_popup_and_leaving_closes_it(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(body="**why** it returns", label="ret"))
        move(e, 1, 6)
        await asyncio.sleep(0.05)
        text = popup_text(e)
        assert text is not None and "### ret" in text and "**why** it returns" in text
        move(e, 4)
        await asyncio.sleep(0.05)
        assert popup_text(e) is None


def test_markdown_wraps_lines_but_not_code() -> None:
    text = "one two three\n- four five six\n```\nseven eight nine\n```"
    assert wrap_markdown(text, 9).split("\n") == [
        "one two", "three", "- four", "  five", "  six", "```", "seven eight nine", "```"]


@async_test
async def test_the_popup_wraps_long_lines(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(body="word " * 40, label="ret"))
        move(e, 1, 6)
        await asyncio.sleep(0.05)
        text = popup_text(e)
        assert text is not None and text.count("word") == 40
        assert all(cell_width(line) <= MAX_WIDTH for line in text.split("\n"))


@async_test
async def test_popup_on_cursor_off_needs_show(tmp_path: Path) -> None:
    def off(api: UserApi) -> None:
        api.values.set(POPUP_ON_CURSOR, False)

    async with env(tmp_path, off) as e:
        await e.add()
        move(e, 1, 6)
        await asyncio.sleep(0.05)
        assert popup_text(e) is None
        await e.api.commands.run(annotations_show)
        assert popup_text(e) is not None
        await e.api.commands.run(annotations_show)  # again: into the popup
        assert client(e.api).view.buffer.name.startswith("*annotation*")
        await e.d.press("q")
        assert popup_text(e) is None


@async_test
async def test_one_popup_says_how_many_more_overlap(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(body="first"), note({"kind": "range", "start_line": 2, "path": "m.py"}, body="second"))
        move(e, 1, 6)
        await asyncio.sleep(0.05)
        text = popup_text(e)
        assert text is not None and "second" in text and "(+1 more here)" in text
        assert len(client(e.api).layout.floats()) == 1


@async_test
async def test_next_and_previous_wrap_and_show(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(body="one"), note(quote("class A"), body="two"))
        await e.api.commands.run(annotations_next)
        assert e.view.selections.main.head == Position(1, 4) and "one" in (popup_text(e) or "")
        await e.d.press("] a")
        assert e.view.selections.main.head == Position(4, 0) and "two" in (popup_text(e) or "")
        await e.d.press("] a")
        assert e.view.selections.main.head == Position(1, 4)
        await e.api.commands.run(annotations_previous)
        assert e.view.selections.main.head == Position(4, 0)


@async_test
async def test_toggle_hides_and_shows_an_origin(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add()
        await e.api.commands.run(annotations_toggle.with_args(origin="agent:t#1"))
        assert layer(e) == []
        await e.api.commands.run(annotations_toggle.with_args(origin="agent:t#1"))
        assert len(layer(e)) == 2  # no label: span and gutter mark


@async_test
async def test_clear_removes_one_origins_annotations(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add()
        [theirs] = await e.add(origin=OTHER_ORIGIN)
        await e.api.commands.run(annotations_clear.with_args(origin=ORIGIN.owner))
        assert [p.id for p in e.annotations.placed()] == [theirs.id]
        assert ORIGIN.owner not in store(e).records


@async_test
async def test_with_several_the_note_at_point_is_offered_first_and_all_last(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(quote("class A")))
        await e.add(origin=OTHER_ORIGIN)
        e.view.select(SelectionSet.cursor(Position(1, 6)))
        for command, left in ((annotations_toggle, 2), (annotations_clear, 0)):
            running = asyncio.create_task(e.api.commands.run(command, view=e.view))
            await until(lambda: client(e.api).prompt.active is not None)
            await until(lambda: " from 2" in screen(e.d))
            shown = screen(e.d)
            places = [shown.rindex(t) for t in (f"{OTHER_ORIGIN.label}  1", f"{ORIGIN.label}  1", "2 from 2")]
            assert places == sorted(places)
            await e.d.type("all")
            await e.d.press("RET")
            await running
            assert len(e.annotations.placed()) == left and not any(o.visible for o in e.annotations.origins())
            for o in e.annotations.origins():  # hidden, none is at point
                e.annotations.set_visible(o.origin.key, True)


@async_test
async def test_long_outline_entries_wrap_and_every_row_goes_to_its_step(tmp_path: Path) -> None:
    long = "a step title long enough that it wraps"
    async with env(tmp_path) as e:
        await e.walkthroughs.start(ORIGIN, draft(note(quote("def f"), label=long), note(quote("class A"), label="A")),
                                  client=client(e.api), view=e.view)
        outline = next(v for v in client(e.api).layout.views() if v.buffer.type.is_a(OUTLINE))
        lines = str(outline.buffer.text).split("\n")
        assert all(cell_width(line) <= WRAP_CELLS for line in lines)
        rows = lines[2:lines.index("  2. A")]  # step 1's
        assert len(rows) == 3 and rows[0].startswith("▶ 1. a step") and rows[2] == "     m.py:1"
        client(e.api).layout.focus(outline)
        for n in (len(rows) + 2, 3):  # step 2's title, then step 1's wrapped title
            outline.select(SelectionSet.cursor(Position(n, 0)))
            await e.d.press("RET")
            assert e.api.service(WalkthroughControl, at=WALKTHROUGH).state.current == (2 if n > 3 else 1)
