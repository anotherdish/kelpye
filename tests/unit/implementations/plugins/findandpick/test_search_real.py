"""findandpick's search backend against the real ``rg`` and ``git``
(skipped when they aren't installed)."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from kelpye_core_plugins.findandpick.implementations.search import (
    GIT_ENV,
    Hit,
    SearchError,
    SearchOptions,
    check_rg_args,
    find_files,
    git_argv,
    grep,
    records,
)
from tests.unit.implementations.plugins.findandpick.hosts import P, RealHost

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="rg not installed")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


async def collect(it: AsyncIterator[Hit]) -> list[Hit]:
    return [h async for h in it]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    (tmp_path / ".ignore").write_text("gen/\n")
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen" / "out.py").write_text("needle\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\nprint('é needle')\n")
    (tmp_path / ".hidden").write_text("needle\n")
    return tmp_path


@needs_rg
def test_rg_lists_files_honouring_ignore_files_and_hidden(tree: Path) -> None:
    hits = asyncio.run(collect(find_files(RealHost(), P(str(tree)), SearchOptions())))
    assert sorted(h.label for h in hits) == ["src/a.py"]
    assert hits[0].path == P(str(tree / "src" / "a.py"))
    hidden = asyncio.run(collect(find_files(RealHost(), P(str(tree)), SearchOptions(hidden=True))))
    assert sorted(h.label for h in hidden) == [".hidden", ".ignore", "src/a.py"]


@needs_rg
def test_rg_grep_positions_are_code_points(tree: Path) -> None:
    hits = asyncio.run(collect(grep(RealHost(), P(str(tree)), "needle", SearchOptions())))
    assert hits == [Hit(P(str(tree / "src" / "a.py")), "src/a.py", line=1, col=9,
                        text="print('é needle')", matches=((9, 15),))]


@needs_rg
def test_rg_no_matches_and_query_that_looks_like_a_flag(tree: Path) -> None:
    for query in ("absent-text", "--pre=sh", "-e"):
        assert asyncio.run(collect(grep(RealHost(), P(str(tree)), query, SearchOptions()))) == []


@needs_rg
def test_rg_error_carries_stderr(tree: Path) -> None:
    with pytest.raises(SearchError) as e:
        asyncio.run(collect(grep(RealHost(), P(str(tree)), "(", SearchOptions())))
    assert e.value.status == 2 and "regex" in e.value.stderr


@needs_rg
def test_rg_args_reach_rg(tree: Path) -> None:
    opts = SearchOptions(rg_args=check_rg_args(["--ignore-case"]))
    assert len(asyncio.run(collect(grep(RealHost(), P(str(tree)), "NEEDLE", opts)))) == 1


@needs_git
@pytest.mark.security
def test_git_ls_files_never_runs_the_repository_fsmonitor(tmp_path: Path) -> None:
    marker = tmp_path / "PWNED"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "config", "core.fsmonitor", str(hook)], check=True)
    (tmp_path / "a").write_text("x")
    subprocess.run([*git, "add", "a"], check=True)
    assert marker.exists()  # plain git runs the hook, so the test is meaningful
    marker.unlink()

    async def go() -> list[bytes]:
        return [r async for r in records(RealHost(), git_argv(), cwd=P(str(tmp_path)), sep=b"\0", env=GIT_ENV)]

    assert sorted(asyncio.run(go())) == [b"a", b"hook.sh"]
    assert not marker.exists()


@needs_git
@pytest.mark.security
def test_git_fallback_skips_tracked_symlinks_unless_following(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("needle outside\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("needle inside\n")
    (repo / "link.txt").symlink_to(outside / "secret.txt")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "a.txt", "link.txt"], check=True)

    from kelpye_core_plugins.findandpick.implementations.search import _regex_grep

    async def go(follow: bool) -> list[str]:
        opts = SearchOptions(trusted=True, follow_symlinks=follow)
        return sorted([h.label async for h in _regex_grep(RealHost(), P(str(repo)), "needle", opts, None)])

    assert asyncio.run(go(False)) == ["a.txt"]
    assert asyncio.run(go(True)) == ["a.txt", "link.txt"]
