"""Diagnostics shown in Buffers (lang/interfaces/diagnostics.py): asked of
every Provider when one says they changed, mapped to the current text,
drawn as Spans, gutter marks and end-of-line text, and stepped through
with next/previous."""

from __future__ import annotations

import asyncio
from pathlib import Path

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.style import UnderlineStyle
from kelpye_core_plugins.lang.interfaces import DIAGNOSTIC_TEXT, DiagnosticText
from kelpye_core_plugins.lang.interfaces.commands import lang_diagnostic_next, lang_diagnostic_previous
from kelpye_core_plugins.lang.interfaces.requests import DiagnosticReport, Diagnostics, Severity
from tests.unit.fakes.providers import Gated, Raise
from tests.unit.interfaces.harness import async_test, core, edit
from tests.unit.interfaces.ui.ui_helpers import until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    at,
    current,
    cursor,
    diag,
    frame_line,
    gutter_of,
    here,
    linter,
    refreshed,
    refreshes,
    reporting,
    setup,
    shown,
    shown_file,
    style_at,
    text_of,
)


def sibling(b: Buffer, name: str) -> Location:
    return Location(at(b).host, at(b).path.with_name(name))


TEXT = "alpha = 1\nbeta = 2\ngamma = 3\ndelta = 4\nomega = 5\n"


@async_test
async def test_push_renders_spans_marks_text(tmp_path: Path) -> None:
    async with core(setup) as (api, d):
        assert d is not None
        b, v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0, 0, "boom", source="lint", code="E1"))
        p.changed(frozenset({at(b)}))
        await refreshed(api, b)
        assert shown(api, b) == [("lint", "boom")]
        await until(lambda: "boom" in text_of(frame_line(d, v, 0)))
        line = frame_line(d, v, 0)
        assert gutter_of(line).strip() == "E"
        style = style_at(d, line, 0)
        assert style.underline and style.underline_style is UnderlineStyle.CURLY and style.underline_color
        assert not style_at(d, line, 1).underline


@async_test
async def test_report_version_mapped(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        old = b.version
        edit(b, Position(0, 0), "new = 0\n")  # the Provider's report predates this line
        p = linter(api)
        p.set(Diagnostics, lambda req: DiagnosticReport(old, (diag(1, 0, "on beta", data=["mine"]),)))
        p.changed()
        await refreshed(api, b)
        [s] = current(api, b)
        assert s.diagnostic.range.start == Position(2, 0) and s.diagnostic.message == "on beta"
        assert s.diagnostic.data == ["mine"]  # the Provider's own, kept through the mapping


@async_test
async def test_too_old_report_dropped(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        old = b.version
        for _ in range(1001):  # more edits than a Buffer keeps
            edit(b, Position(0, 0), "x")
        p = linter(api)
        p.set(Diagnostics, lambda req: DiagnosticReport(old, (diag(1, 0, "stale"),)))
        p.changed()
        await refreshed(api, b)
        assert shown(api, b) == []
        p.set(Diagnostics, lambda req: DiagnosticReport(req.version + 5, (diag(1, 0, "future"),)))
        p.changed()
        await refreshed(api, b, 2)
        assert shown(api, b) == []


@async_test
async def test_edit_during_ask_keeps_previous(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(1, 0, "first"))
        p.changed()
        await refreshed(api, b)
        gate = Gated(reporting(diag(3, 0, "second")))
        p.set(Diagnostics, gate)
        p.changed()
        await until(lambda: len(p.asked) == 2)
        edit(b, Position(0, 0), "top\n")
        gate.open()
        await until(lambda: len(p.asked) == 3)  # asked again for the edited text
        await refreshed(api, b, 2)
        assert refreshes(api, b) == 2  # the answer to the edited-away version never showed
        [s] = current(api, b)
        assert (s.diagnostic.message, s.diagnostic.range.start.line) == ("second", 3)


@async_test
async def test_union_and_withdrawn_provider_cleared(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        lint = linter(api, diag(2, 0, "from lint"))
        types = linter(api, diag(0, 0, "from types", Severity.WARNING), name="types")
        lint.changed()
        await refreshed(api, b)
        assert shown(api, b) == [("types", "from types"), ("lint", "from lint")]
        count = refreshes(api, b)
        types.close()
        await refreshed(api, b, count + 1)
        assert shown(api, b) == [("lint", "from lint")]


@async_test
async def test_missed_answer_keeps_cache(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(1, 0, "kept"))
        p.changed()
        await refreshed(api, b)
        p.set(Diagnostics, Raise())
        p.changed()
        await refreshed(api, b, 2)
        assert shown(api, b) == [("lint", "kept")]
        p.set(Diagnostics, None)  # nothing to say: none
        p.changed()
        await refreshed(api, b, 3)
        assert shown(api, b) == []


@async_test
async def test_text_modes(tmp_path: Path) -> None:
    async with core(setup) as (api, d):
        assert d is not None
        b, v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0, 0, "on alpha"), diag(2, 0, "on gamma"), diag(2, 1, "also gamma", Severity.HINT))
        p.changed()
        await refreshed(api, b)
        await until(lambda: "on alpha" in text_of(frame_line(d, v, 0)))  # CURRENT_LINE: the cursor's line
        assert "on gamma" not in text_of(frame_line(d, v, 2))
        cursor(v, 2)
        await until(lambda: "on gamma (+1)" in text_of(frame_line(d, v, 2)))
        assert "on alpha" not in text_of(frame_line(d, v, 0))
        api.values.set(DIAGNOSTIC_TEXT, DiagnosticText.ALL)
        await until(lambda: "on alpha" in text_of(frame_line(d, v, 0)) and "on gamma" in text_of(frame_line(d, v, 2)))
        api.values.set(DIAGNOSTIC_TEXT, DiagnosticText.NONE)
        await until(lambda: "on gamma" not in text_of(frame_line(d, v, 2)))
        assert "on alpha" not in text_of(frame_line(d, v, 0))
        assert gutter_of(frame_line(d, v, 2)).strip() == "E"  # the line's worst


@async_test
async def test_burst_coalesced(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0))
        for _ in range(20):
            p.changed()
        await refreshed(api, b)
        await asyncio.sleep(0.15)
        assert len(p.asked) == 1 and refreshes(api, b) == 1


@async_test
async def test_other_location_ignored(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        p = linter(api, diag(0))
        b, _v = await shown_file(api, tmp_path, TEXT)
        await refreshed(api, b)  # shown: asked once
        other = await api.buffers.open(sibling(b, "other.py"))
        p.changed(frozenset({at(other)}))
        await asyncio.sleep(0.15)
        assert len(p.asked) == 1 and refreshes(api, b) == 1  # other.py isn't shown; m.py wasn't named
        p.changed(frozenset({at(b)}))
        await refreshed(api, b, 2)


@async_test
async def test_hidden_buffer_refreshed_when_shown(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        hidden = await api.buffers.open(sibling(b, "hidden.py"))
        p = linter(api, diag(0, 0, "x"))
        p.changed()
        await refreshed(api, b)
        assert all(r.buffer is b for r in p.asked_of(Diagnostics))  # only shown Buffers are asked about
        v.show(hidden)
        await refreshed(api, hidden)
        assert shown(api, hidden) == [("lint", "x")]


@async_test
async def test_next_prev_wrap_count_severity(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0, 2, "w", Severity.WARNING), diag(2, 1, "e"), diag(4, 3, "h", Severity.HINT))
        p.changed()
        await refreshed(api, b)
        cursor(v, 1)
        await api.commands.run(lang_diagnostic_next)
        assert here(v) == (2, 1)
        await api.commands.run(lang_diagnostic_next.with_args(count=2))
        assert here(v) == (0, 2)  # wrapped past the last
        await api.commands.run(lang_diagnostic_previous)
        assert here(v) == (4, 3)  # and back
        await api.commands.run(lang_diagnostic_next.with_args(severity="error"))
        assert here(v) == (2, 1)
        await api.commands.run(lang_diagnostic_previous.with_args(severity="warning"))
        assert here(v) == (0, 2)
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "\n")])  # shown positions follow edits
        await api.commands.run(lang_diagnostic_next.with_args(severity="error"))
        assert here(v) == (3, 1)
