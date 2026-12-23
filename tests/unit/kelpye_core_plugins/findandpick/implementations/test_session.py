"""findandpick's pieces: the results pane, export lines, span names, and the
trust a search root runs under."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace, WorkspaceReasonKind
from kelpye.interfaces.runtime.command import CommandContext
from kelpye_core_plugins.findandpick.interfaces import Entry, SearchStart
from kelpye.interfaces.ui.prompt import ActivePrompt, Candidate
from kelpye_core_plugins.findandpick.implementations.export import export_line
from kelpye_core_plugins.findandpick.implementations.pickers import FilesPicker, LiveGrepPicker
from kelpye_core_plugins.findandpick.implementations.session import FindAndPick, span_name
from kelpye_core_plugins.findandpick.implementations.ui import render, runs
from tests import own_init
from tests.unit.interfaces.harness import async_test, core, file, register, view, workspace

ROOT = PurePosixPath("/w")


def prompt(candidates: list[Candidate[Any]], selected: int | None, **kw: Any) -> ActivePrompt:
    return ActivePrompt("files: ", None, False, tuple(candidates), selected, True, multi=True,  # type: ignore[arg-type]
                        total=kw.pop("total", len(candidates)), **kw)


def test_render_shows_status_marks_selection_and_matches() -> None:
    cands = [Candidate("src/a.py", 1, positions=(4,)), Candidate("b.py", 2, "detail\nmore")]
    body, spans = render(prompt(cands, 1, marked=frozenset({0}), marks=1, loading=True, total=7), height=5, width=40)
    assert body.splitlines() == ["2/7  1 marked  …", "+ src/a.py", "  b.py  detail more"]
    faces = {(s.range.start.line, s.range.start.col, s.range.end.col, s.face) for s in spans}
    assert (1, 0, 1, "findandpick-marked") in faces
    assert (1, 6, 7, "findandpick-match") in faces  # "a" after the mark column
    assert (2, 0, len("  b.py  detail more"), "findandpick-selected") in faces


def test_render_highlights_detail_matches_and_clips_them() -> None:
    cands = [Candidate("quit", 1, "to disk", detail_positions=(3, 4, 5, 6))]
    for width, end in ((40, 15), (13, 13)):
        body, spans = render(prompt(cands, None), height=5, width=width)
        (match,) = [s.range for s in spans if s.face == "findandpick-match"]
        assert (match.start.col, match.end.col) == (11, end)
        assert body.splitlines()[1][11:end] == "disk"[: end - 11]


def test_render_scrolls_to_the_selection_and_cuts_to_width() -> None:
    cands = [Candidate(f"file-{i:02}-with-a-long-name.py", i) for i in range(30)]
    body, _ = render(prompt(cands, 25), height=5, width=12)
    lines = body.splitlines()
    assert len(lines) == 5 and lines[-1] == "  file-25-wi" and all(len(line) <= 12 for line in lines)


def test_render_puts_the_root_above_the_status_within_the_height() -> None:
    cands = [Candidate(f"{i}.py", i) for i in range(9)]
    body, spans = render(prompt(cands, 4), height=4, width=20, root="~/src/")
    assert body.splitlines() == ["~/src/", "9/9", "  3.py", "  4.py"]
    faces = {(s.range.start.line, s.face) for s in spans}
    assert {(0, "findandpick-root"), (1, "findandpick-status"), (3, "findandpick-selected")} <= faces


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


def local(path: Path) -> Location:
    return Location.parse(path.as_uri())


@pytest.mark.security
@async_test
async def test_git_may_run_only_where_saved_trust_covers_the_root(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (tmp_path / "other").mkdir()
    (root / "sub").mkdir()
    async with core(own_init.activate) as (api, _):
        view(api).show(await api.buffers.open(file(root, "a.py", "x = 1\n")))
        fap = FindAndPick(api)
        got: list[tuple[PurePosixPath, bool]] = []

        async def t_context(ctx: CommandContext, cwd: str | None = None) -> None:
            fctx = await fap.context(ctx, cwd)
            got.append((fctx.root, fctx.options.trusted))

        name = register(api, t_context, "t-context").name

        async def trusted(cwd: str | None = None) -> bool:
            await api.commands.run(name, cwd=cwd)
            return got[-1][1]

        assert not await trusted() and got[-1][0] == PurePosixPath(root)
        await api.workspaces.trust(local(tmp_path), TrustSource.COMMAND)  # an ancestor of the root
        assert await trusted() and await trusted(str(tmp_path / "other"))
        await api.workspaces.untrust(local(tmp_path))
        await api.workspaces.trust(local(root / "sub"), TrustSource.COMMAND)  # beneath the root only
        assert not await trusted() and await trusted(str(root / "sub"))


@async_test
async def test_searches_run_at_the_current_workspace_and_picks_adopt_it(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    async with core(own_init.activate) as (api, _):
        view(api).show(await api.buffers.open(file(root, "a.py", "x = 1\n")))  # fills the Current Workspace
        view(api).show(await api.buffers.open(file(other, "b.py", "y = 2\n")))
        fap = FindAndPick(api)
        got: list[Any] = []

        async def t_context(ctx: CommandContext) -> None:
            got.append(await fap.context(ctx, None))

        await api.commands.run(register(api, t_context, "t-context"))
        [fctx] = got
        assert fctx.root == PurePosixPath(root) and fctx.workspace == Workspace(local(root))
        loose = file(tmp_path, "loose/c.py", "z = 3\n")
        await FilesPicker(FilesPicker.Config()).act("default", [Entry("c.py", "c.py", location=loose)], fctx)
        w = view(api).buffer.workspace_binding
        assert w is not None and (w.workspace, w.kind, w.referrer) == (
            Workspace(local(root)), WorkspaceReasonKind.ADOPTED, None)


@pytest.mark.security
@async_test
async def test_the_effective_root_is_searched_under_its_own_trust(tmp_path: Path) -> None:
    root, other = workspace(tmp_path), tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    async with core(own_init.activate) as (api, _):
        view(api).show(await api.buffers.open(file(root, "a.py", "x = 1\n")))  # fills the Current Workspace
        await api.workspaces.trust(local(root), TrustSource.COMMAND)
        view(api).show(await api.buffers.open(file(other, "b.py", "y = 2\n")))
        fap = FindAndPick(api)
        got: list[tuple[PurePosixPath, bool]] = []

        async def t_context(ctx: CommandContext) -> None:
            for start in (SearchStart.EFFECTIVE, SearchStart.CURRENT):
                fctx = await fap.context(ctx, None, start)
                got.append((fctx.root, fctx.options.trusted))
            switched = await fap._rerooted(fctx, local(other))
            got.append((switched.root, switched.options.trusted))

        await api.commands.run(register(api, t_context, "t-context"))
        assert got == [(PurePosixPath(other), False), (PurePosixPath(root), True), (PurePosixPath(other), False)]
