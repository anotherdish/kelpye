"""findandpick's pure pieces: the results pane, export lines and span names."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye_core_plugins.findandpick.interfaces import Entry
from kelpye.interfaces.ui.prompt import ActivePrompt, Candidate
from kelpye_core_plugins.findandpick.implementations.export import export_line
from kelpye_core_plugins.findandpick.implementations.pickers import FilesPicker, LiveGrepPicker
from kelpye_core_plugins.findandpick.implementations.session import span_name
from kelpye_core_plugins.findandpick.implementations.ui import render, runs

ROOT = PurePosixPath("/w")


def prompt(candidates: list[Candidate[Any]], selected: int | None, **kw: Any) -> ActivePrompt:
    return ActivePrompt("files: ", None, False, tuple(candidates), selected, True, multi=True,  # type: ignore[arg-type]
                        total=kw.pop("total", len(candidates)), **kw)


def test_render_shows_status_marks_selection_and_matches() -> None:
    cands = [Candidate("src/a.py", 1, positions=(4,)), Candidate("b.py", 2, "detail\nmore")]
    body, spans = render(prompt(cands, 1, marked=frozenset({0}), marks=1, loading=True, total=7), rows=5, width=40)
    assert body.splitlines() == ["2/7  1 marked  …", "+ src/a.py", "  b.py  detail more"]
    faces = {(s.range.start.line, s.range.start.col, s.range.end.col, s.face) for s in spans}
    assert (1, 0, 1, "findandpick-marked") in faces
    assert (1, 6, 7, "findandpick-match") in faces  # "a" after the mark column
    assert (2, 0, len("  b.py  detail more"), "findandpick-selected") in faces


def test_render_scrolls_to_the_selection_and_cuts_to_width() -> None:
    cands = [Candidate(f"file-{i:02}-with-a-long-name.py", i) for i in range(30)]
    body, _ = render(prompt(cands, 25), rows=4, width=12)
    lines = body.splitlines()
    assert len(lines) == 5 and lines[-1] == "  file-25-wi" and all(len(line) <= 12 for line in lines)


def test_runs_merges_adjacent_positions() -> None:
    assert runs([5, 1, 2, 3]) == [(1, 4), (5, 6)]


def test_export_lines() -> None:
    loc = Location(LOCAL, ROOT / "src/a.py")
    assert export_line(Entry("src/a.py:3:5: x = 1", 0, location=loc, line=2, col=4, text="x = 1"), ROOT) \
        == "src/a.py:3:5: x = 1"
    assert export_line(Entry("src/a.py", 0, location=loc), ROOT) == "src/a.py"
    outside = Location(LOCAL, PurePosixPath("/etc/hosts"))
    assert export_line(Entry("hosts", 0, location=outside, line=0), ROOT) == "/etc/hosts:1:1: hosts"
    assert export_line(Entry("file-open", "file-open"), ROOT) == "file-open"


def test_span_names_carry_the_picker() -> None:
    assert span_name("find", FilesPicker) == "findandpick.find.files"
    assert span_name("rank", LiveGrepPicker) == "findandpick.rank.live-grep"
