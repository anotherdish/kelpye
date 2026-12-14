"""The Python walker: the fallback file listing when rg isn't on the Host."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import pytest

from kelpye_core_plugins.findandpick.implementations.walk import WalkLimits, walk
from tests.unit.implementations.plugins.findandpick.hosts import FakeHost, Link, P


def run(tree: Mapping[str, bytes | None | Link], **kw: object) -> tuple[list[str], FakeHost]:
    host = FakeHost({"/r": None, **tree})

    async def go() -> list[str]:
        return [str(p) async for p in walk(host, P("/r"), **kw)]  # type: ignore[arg-type]

    return asyncio.run(go()), host


def test_lists_files_relative_in_name_order() -> None:
    files, _ = run({"/r/b": b"", "/r/a": b"", "/r/d": None, "/r/d/c": b""})
    assert files == ["a", "b", "d/c"]


def test_hidden_names_are_skipped_unless_asked() -> None:
    tree = {"/r/.env": b"", "/r/.cfg": None, "/r/.cfg/x": b"", "/r/v": b""}
    assert run(tree)[0] == ["v"]
    assert sorted(run(tree, hidden=True)[0]) == [".cfg/x", ".env", "v"]


def test_git_directory_is_never_entered() -> None:
    files, host = run({"/r/.git": None, "/r/.git/config": b"", "/r/a": b""}, hidden=True)
    assert files == ["a"]
    assert P("/r/.git") not in host.listed


def test_gitignore_patterns_negation_and_directories() -> None:
    files, host = run({
        "/r/.gitignore": b"*.log\n!keep.log\nbuild/\n/top\n",
        "/r/a.log": b"", "/r/keep.log": b"", "/r/top": b"", "/r/build": None, "/r/build/x": b"",
        "/r/s": None, "/r/s/top": b"", "/r/s/b.log": b"",
    })
    assert files == ["keep.log", "s/top"]
    assert P("/r/build") not in host.listed  # ignored directories aren't entered


def test_nested_ignore_file_overrides_parent_and_applies_below_its_directory() -> None:
    files, _ = run({
        "/r/.gitignore": b"*.tmp\n",
        "/r/s": None, "/r/s/.gitignore": b"!x.tmp\nlocal\n",
        "/r/s/x.tmp": b"", "/r/s/y.tmp": b"", "/r/s/local": b"", "/r/local": b"", "/r/x.tmp": b"",
    })
    assert files == ["local", "s/x.tmp"]


def test_dot_ignore_files_are_honoured() -> None:
    assert run({"/r/.ignore": b"gen\n", "/r/gen": b"", "/r/src": b""})[0] == ["src"]


def test_oversized_ignore_file_is_ignored() -> None:
    files, _ = run({"/r/.gitignore": b"a\n" + b"#" * (1 << 20), "/r/a": b""})
    assert files == ["a"]


def test_symlinks_are_skipped_unless_followed() -> None:
    tree = {"/r/f": b"", "/r/lf": Link("f"), "/r/d": None, "/r/d/g": b"", "/r/ld": Link("d")}
    assert run(tree)[0] == ["f", "d/g"]
    assert sorted(run(tree, follow_symlinks=True)[0]) == ["d/g", "f", "ld/g", "lf"]


@pytest.mark.security
def test_symlink_loop_is_cut_by_the_depth_cap() -> None:
    files, host = run({"/r/a": b"", "/r/loop": Link("/r")}, follow_symlinks=True,
                      limits=WalkLimits(max_depth=4))
    assert files == ["a", "loop/a", "loop/loop/a", "loop/loop/loop/a"]
    assert len(host.listed) == 4


@pytest.mark.security
def test_directory_and_result_caps() -> None:
    tree: dict[str, bytes | None | Link] = {f"/r/d{i}": None for i in range(10)}
    tree |= {f"/r/d{i}/f": b"" for i in range(10)}
    files, host = run(tree, limits=WalkLimits(max_dirs=3))
    assert len(host.listed) == 3 and len(files) == 2
    assert len(run(tree, limits=WalkLimits(max_results=4))[0]) == 4


def test_unreadable_directory_is_skipped() -> None:
    class Denied(FakeHost):
        async def list_dir(self, path):  # type: ignore[no-untyped-def]
            if path == P("/r/secret"):
                raise PermissionError(str(path))
            return await super().list_dir(path)

    host = Denied({"/r": None, "/r/secret": None, "/r/secret/x": b"", "/r/a": b""})

    async def go() -> list[str]:
        return [str(p) async for p in walk(host, P("/r"))]

    assert asyncio.run(go()) == ["a"]
