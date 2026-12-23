"""The diagnostics pickers: the current Buffer's shown diagnostics, and the
project's, where an open Buffer's shown ones beat a Provider's copy."""

from __future__ import annotations

from pathlib import Path

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.lang.interfaces.commands import lang_diagnostics_pick, lang_workspace_diagnostics_pick
from kelpye_core_plugins.lang.interfaces.requests import FileDiagnostics, Severity, WorkspaceDiagnostics
from tests.unit.interfaces.harness import async_test, core
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    at,
    diag,
    linter,
    project,
    provider,
    refreshed,
    setup,
    shown_file,
)

TEXT = "import os\nx = 1\n"


@async_test
async def test_buffer_entries_with_provenance(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        lint = linter(api, diag(1, 4, "x unused\nmore", Severity.WARNING, source="ruff", code="F841"),
                      diag(0, 7, "os unused"))
        lint.changed()
        await refreshed(api, b)
        rows = await api.commands.run(lang_diagnostics_pick, unattended=True)
        assert [(r["label"], r["detail"], r["line"], r["col"]) for r in rows] == [
            ("1:8: error: os unused", "[lint]", 1, 8), ("2:5: warning: x unused", "[lint] ruff F841", 2, 5)]


@async_test
async def test_workspace_includes_unopened(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, project(tmp_path), TEXT)
        unopened = Location(at(b).host, tmp_path / "lib" / "other.py")
        provider(api, "py", {WorkspaceDiagnostics: (FileDiagnostics(unopened, (diag(2, 0, "undefined y"),)),)},
                 at=Location(at(b).host, tmp_path))
        rows = await api.commands.run(lang_workspace_diagnostics_pick, unattended=True)
        assert [(r["label"], r["detail"], r["path"]) for r in rows] == [
            ("lib/other.py:3:1: error: undefined y", "[py]", str(unopened.path))]
        assert api.buffers.find(unopened) is None


@async_test
async def test_open_buffer_beats_workspace_copy(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, project(tmp_path), TEXT)
        unopened = Location(at(b).host, tmp_path / "other.py")
        provider(api, "py", {WorkspaceDiagnostics: (FileDiagnostics(at(b), (diag(0, 0, "stale copy"),)),
                                                    FileDiagnostics(unopened, (diag(0, 0, "elsewhere"),)))})
        lint = linter(api, diag(1, 0, "live"))
        lint.changed()
        await refreshed(api, b)
        rows = await api.commands.run(lang_workspace_diagnostics_pick, unattended=True)
        assert [r["label"] for r in rows] == ["m.py:2:1: error: live", "other.py:1:1: error: elsewhere"]
