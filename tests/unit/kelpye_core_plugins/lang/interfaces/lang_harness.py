"""Helpers shared by the lang UI contracts: a core with ``lang`` enabled, a
file shown in the active View, and diagnostics to report."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.runtime.provider import Request
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.client import Frame, Line, ResolvedStyle
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lang.interfaces.diagnostics import DiagnosticsShown, Shown, ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeLocation,
    Diagnostic,
    DiagnosticReport,
    Diagnostics,
    Severity,
)
from tests.unit.fakes.providers import FakeProvider, Reply
from tests.unit.interfaces.harness import Driver, editing, file, logged, view
from tests.unit.interfaces.ui.ui_helpers import until


def setup(api: UserApi) -> None:
    editing(api)
    api.enable(LangPlugin)


async def shown_file(api: PluginApi, tmp_path: Path, text: str, name: str = "m.py") -> tuple[Buffer, View]:
    """``text`` in a file, shown in the active View with the cursor at the start."""
    b = await api.buffers.open(file(tmp_path, name, text))
    v = view(api)
    v.show(b)
    return b, v


def project(tmp_path: Path) -> Path:
    """Mark ``tmp_path`` a Workspace root: the first file shown from it fills the Current Workspace, where
    project-wide pickers search."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return tmp_path


def at(buffer: Buffer) -> Location:
    assert buffer.location is not None
    return buffer.location


def rng(line: int, col: int, end_col: int | None = None, end_line: int | None = None) -> Range:
    return Range(Position(line, col), Position(line if end_line is None else end_line,
                                               col + 1 if end_col is None else end_col))


def diag(line: int, col: int = 0, message: str = "bad", severity: Severity = Severity.ERROR, **kw: Any) -> Diagnostic:
    return Diagnostic(range=rng(line, col), severity=severity, message=message, **kw)


def reporting(*items: Diagnostic) -> Callable[[Diagnostics], DiagnosticReport]:
    """A Reply: ``items`` as of the asked version."""
    return lambda req: DiagnosticReport(req.version, items)


def linter(api: PluginApi, *items: Diagnostic, name: str = "lint", **kw: Any) -> FakeProvider:
    return FakeProvider(api, name, {Diagnostics: reporting(*items)}, **kw)


def provider(api: PluginApi, name: str, script: dict[type[Request[Any]], Reply[Any]], **kw: Any) -> FakeProvider:
    return FakeProvider(api, name, script, **kw)


def refreshes(api: PluginApi, buffer: Buffer) -> int:
    return sum(1 for r in logged(api, DiagnosticsShown) if r.event.buffer == buffer.id)


async def refreshed(api: PluginApi, buffer: Buffer, count: int = 1) -> None:
    """Wait for the ``count``-th ``DiagnosticsShown`` of ``buffer``."""
    await until(lambda: refreshes(api, buffer) >= count)


def shown(api: PluginApi, buffer: Buffer) -> list[tuple[str, str]]:
    """(provider name, message) of what ``buffer`` shows, in order."""
    return [(s.provider.name, s.diagnostic.message) for s in api.service(ShownDiagnostics).current(buffer)]


def current(api: PluginApi, buffer: Buffer) -> list[Shown]:
    return list(api.service(ShownDiagnostics).current(buffer))


def cursor(v: View, line: int, col: int = 0) -> None:
    v.select(SelectionSet.cursor(Position(line, col)))


def here(v: View) -> tuple[int, int]:
    p = v.selections.main.head
    return p.line, p.col


def loc(location: Location, line: int, col: int = 0) -> CodeLocation:
    return CodeLocation(location, rng(line, col))


def frame_line(d: Driver, v: View, line: int) -> Line:
    vf = d.view_frame(v.id)
    assert vf is not None
    return next(ln for ln in vf.lines if ln.number == line)


def text_of(line: Line) -> str:
    return "".join(r.text for r in line.runs)


def gutter_of(line: Line) -> str:
    return "".join(r.text for r in line.gutter)


def style_at(d: Driver, line: Line, col: int) -> ResolvedStyle:
    """The style of the cell at ``col`` of ``line``'s text."""
    for r in line.runs:
        if col < len(r.text):
            return frame(d).styles[r.style]
        col -= len(r.text)
    raise IndexError(col)


def frame(d: Driver) -> Frame:
    assert d.frame is not None
    return d.frame


def notified(api: PluginApi, level: Level | None = None) -> list[str]:
    return [n.text for n in api.notifications.history() if level is None or n.level is level]
