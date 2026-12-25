"""The checkpoint store (threads/checkpoints.py), with the real Git."""

from __future__ import annotations

import asyncio
import os
import stat
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

import pytest

from kelpye.implementations.conversations.checkpoints import (
    MAX_UNTRACKED,
    CheckpointFailed,
    Checkpoints,
    blob_id,
    root_of,
)
from kelpye.implementations.core.hosts import LocalHost
from kelpye.interfaces.runtime.agent_sessions import SessionId, TreeId
from tests.unit.interfaces.harness import async_test, core

T = SessionId("t0123456789ab")


def git(dir: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=dir, check=True, capture_output=True)


@asynccontextmanager
async def opened(tmp_path: Path) -> AsyncIterator[tuple[Path, Checkpoints]]:
    root = tmp_path / "ws"
    root.mkdir()
    async with core(attach=False) as (api, _):
        host = LocalHost(api.core)
        store = await Checkpoints.open(host, PurePosixPath(root), PurePosixPath(tmp_path / "state"))
        assert store is not None
        yield root, store


async def names(store: Checkpoints, tree: TreeId) -> list[str]:
    return sorted(await store.files(tree))


@async_test
async def test_it_holds_what_git_would_and_only_the_user_can_read_it(tmp_path: Path) -> None:
    async with opened(tmp_path) as (root, store):
        git(root, "init")
        (root / ".gitignore").write_text("*.log\nbuild/\n")
        (root / ".git/info/exclude").write_text("mine.txt\n")
        for name in ("a.py", "kept.log", "other.log", "mine.txt", "sp ace\n.py"):
            (root / name).write_text(name)
        (root / "build").mkdir()
        (root / "build/x").write_text("x")
        (root / "big.bin").write_bytes(b"\0" * (MAX_UNTRACKED + 1))
        (root / "tracked.bin").write_bytes(b"\1" * (MAX_UNTRACKED + 1))
        (root / "nested").mkdir()
        git(root / "nested", "init")
        (root / "nested/n.py").write_text("n")
        git(root, "add", "-f", "kept.log", "tracked.bin", "a.py")
        before = (root / ".git/index").read_bytes()
        tree = await store.capture(T, "u1-start")
        assert await names(store, tree) == [".gitignore", "a.py", "kept.log", "sp ace\n.py", "tracked.bin"]
        assert (root / ".git/index").read_bytes() == before
        assert stat.S_IMODE(os.stat(store.dir).st_mode) == 0o700


@async_test
async def test_changes_between_captures(tmp_path: Path) -> None:
    async with opened(tmp_path) as (root, store):
        for name in ("same", "edited", "gone", "swapped"):
            (root / name).write_text(name)
        a = await store.capture(T, "a")
        assert await store.capture(T, "again") == a and await store.changes(a, a) == {}
        (root / "edited").write_text("new")
        (root / "edited").chmod(0o755)
        (root / "gone").unlink()
        (root / "swapped").unlink()
        (root / "swapped").mkdir()
        (root / "swapped/in").write_text("in")
        (root / "link").symlink_to("same")
        b = await store.capture(T, "b")
        got = await store.changes(a, b)
        assert set(got) == {"edited", "gone", "swapped", "swapped/in", "link"}
        old, new = got["edited"]
        assert old is not None and new is not None and (old.mode, new.mode) == ("100644", "100755")
        assert new.oid == blob_id(b"new") and await store.read(new.oid) == b"new"
        assert got["gone"][1] is None and got["swapped"][1] is None and got["swapped/in"][0] is None
        assert "-edited" in await store.patch(a, b)


@pytest.mark.security
@async_test
async def test_nothing_the_directory_configures_runs_or_changes_bytes(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    ran = tmp_path / "ran"
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "elsewhere-index"))
    async with opened(tmp_path) as (root, store):
        monkeypatch.delenv("GIT_DIR")
        monkeypatch.delenv("GIT_INDEX_FILE")
        git(root, "init")
        for key in ("core.fsmonitor", "filter.evil.clean", "filter.evil.smudge", "diff.evil.command",
                    "diff.evil.textconv", "merge.evil.driver"):
            git(root, "config", key, f"touch {ran}")
        for hook in ("post-index-change", "reference-transaction", "pre-auto-gc"):
            (root / ".git/hooks" / hook).write_text(f"#!/bin/sh\ntouch {ran}\n")
            (root / ".git/hooks" / hook).chmod(0o755)
        (root / ".gitattributes").write_text("* text=auto eol=lf ident filter=evil diff=evil merge=evil\n")
        data = b"$Id$\r\nx\r\n"
        (root / "f").write_bytes(data)
        a = await store.capture(T, "a")
        (root / "f").write_bytes(data + b"y\r\n")
        b = await store.capture(T, "b")
        old = (await store.changes(a, b))["f"][0]
        assert old is not None and await store.read(old.oid) == data
        await store.patch(a, b)
        await store.trim(1, {T})
        assert not ran.exists()


@pytest.mark.security
@async_test
async def test_a_git_the_directory_holds_isnt_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "ws"
    (root / "bin").mkdir(parents=True)
    (root / "bin/git").write_text("#!/bin/sh\n")
    (root / "bin/git").chmod(0o755)
    monkeypatch.setenv("PATH", str(root / "bin"))
    async with core(attach=False) as (api, _):
        assert await Checkpoints.open(LocalHost(api.core), PurePosixPath(root), PurePosixPath(tmp_path)) is None


@async_test
async def test_merging_keeps_both_sides_unless_they_overlap(tmp_path: Path) -> None:
    async with opened(tmp_path) as (root, store):
        texts = {"base": "1\n2\n3\n4\n5\n", "mine": "one\n2\n3\n4\n5\n", "theirs": "1\n2\n3\n4\nfive\n", "clash": "uno\n2\n3\n4\n5\n"}
        for name, text in texts.items():
            (root / name).write_text(text)
        files = await store.files(await store.capture(T, "a"))
        merged = await store.merge(files["mine"].oid, files["base"].oid, files["theirs"].oid)
        assert merged is not None and await store.read(merged) == b"one\n2\n3\n4\nfive\n"
        assert await store.merge(files["mine"].oid, files["base"].oid, files["clash"].oid) is None


@async_test
async def test_trimming_drops_the_oldest_first_and_dropping_a_thread_all_of_its(tmp_path: Path) -> None:
    other = SessionId("tffffffffffff")
    async with opened(tmp_path) as (root, store):
        trees = []
        for n in range(4):
            (root / "f").write_bytes(os.urandom(300_000))
            trees.append(await store.capture(T, f"{n}"))
            await asyncio.sleep(0.002)
        await store.trim(700_000, {T})
        with pytest.raises(CheckpointFailed, match="dropped"):
            await store.files(trees[0])
        assert await names(store, trees[3]) == ["f"]
        (root / "f").write_bytes(b"other")
        kept = await store.capture(other, "a")
        await store.drop(T)
        with pytest.raises(CheckpointFailed):
            await store.files(trees[3])
        assert await names(store, kept) == ["f"]


@async_test
async def test_a_capture_stopped_midway_doesnt_block_the_next(tmp_path: Path) -> None:
    async with opened(tmp_path) as (root, store):
        await store.capture(T, "a")
        for n in range(300):
            (root / f"f{n}").write_bytes(os.urandom(20_000))
        for delay in (0.0, 0.002, 0.005, 0.01, 0.02):
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(delay):
                    await store.capture(T, "b")
                    raise TimeoutError
        assert len(await names(store, await store.capture(T, "c"))) == 300


@async_test
async def test_the_root_is_the_repository_but_never_home_or_above(tmp_path: Path) -> None:
    home, state = tmp_path / "home", PurePosixPath(tmp_path / "home/.local/state/kelpye")
    (home / "dots").mkdir(parents=True)
    (home / "repo/.git").mkdir(parents=True)
    (home / "repo/src/deep").mkdir(parents=True)
    (home / ".git").mkdir()
    async with core(attach=False) as (api, _):
        class Host(LocalHost):
            @property
            def home(self) -> PurePosixPath:
                return PurePosixPath(home)

        host = Host(api.core)
        for cwd, root in ((home, None), (tmp_path, None), (Path("/"), None), (home / "dots", home / "dots"),
                          (home / "repo/src/deep", home / "repo"), (home / ".local", None)):
            got = await root_of(host, PurePosixPath(cwd), state)
            assert got == (PurePosixPath(root) if root is not None else None), cwd
