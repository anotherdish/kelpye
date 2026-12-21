"""``Host.which``, ``Host.realpath``, ``Host.rename`` and ``Host.remove`` (hosts/host.py).

``which`` must find only what ``spawn`` would run, never a program planted in
the working directory; ``remove`` must never follow a symlink out of the tree
it was asked to delete.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL
from tests.unit.interfaces.harness import async_test, core

P = PurePosixPath


def _program(path: Path, mode: int = 0o755) -> Path:
    path.write_bytes(b"#!/bin/sh\n")
    path.chmod(mode)
    return path


# which


@async_test
async def test_which_finds_first_executable_on_path(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _program(tmp_path / "a" / "tool", 0o644)
    found = _program(tmp_path / "b" / "tool")
    _program(tmp_path / "b" / "other")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        path = f"{tmp_path / 'a'}:{tmp_path / 'b'}"
        assert await host.which("tool", env={"PATH": path}) == P(found)
        assert await host.which("missing", env={"PATH": path}) is None


@async_test
async def test_which_skips_non_executables_and_directories(tmp_path: Path) -> None:
    _program(tmp_path / "plain", 0o644)
    (tmp_path / "dir").mkdir(mode=0o755)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        assert await host.which("plain", env={"PATH": str(tmp_path)}) is None
        assert await host.which("dir", env={"PATH": str(tmp_path)}) is None


@pytest.mark.security
@async_test
async def test_which_ignores_relative_path_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _program(tmp_path / "planted")
    (tmp_path / "bin").mkdir()
    monkeypatch.chdir(tmp_path)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        for path in ("", ".", ":", "bin/..", "./"):
            assert await host.which("planted", env={"PATH": path}) is None, path


@async_test
async def test_which_uses_env_path_over_the_hosts(tmp_path: Path) -> None:
    found = _program(tmp_path / "only-here")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        assert await host.which("only-here") is None
        assert await host.which("only-here", env={"PATH": str(tmp_path)}) == P(found)


@pytest.mark.security
@async_test
async def test_which_skips_entries_whose_real_path_is_within_exclude(tmp_path: Path) -> None:
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    (ws / "bin").mkdir(parents=True)
    outside.mkdir()
    _program(ws / "bin" / "tool")
    found = _program(outside / "tool")
    (tmp_path / "linked").symlink_to(ws / "bin")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        path = f"{tmp_path / 'linked'}:{ws / 'bin'}:{outside}"
        assert await host.which("tool", env={"PATH": path}, exclude=P(ws)) == P(found)
        via_link = tmp_path / "ws-link"
        via_link.symlink_to(ws)
        assert await host.which("tool", env={"PATH": path}, exclude=P(via_link)) == P(found)
        assert await host.which("tool", env={"PATH": path}) == P(tmp_path / "linked" / "tool")


@pytest.mark.security
@async_test
async def test_which_name_with_slash_or_nul_raises(tmp_path: Path) -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        for name in ("bin/sh", "/bin/sh", "sh\0"):
            with pytest.raises(ValueError):
                await host.which(name, env={"PATH": "/bin"})


# realpath


@async_test
async def test_realpath_resolves_links(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "sub").mkdir(parents=True)
    (tmp_path / "abs").symlink_to(real, target_is_directory=True)
    (real / "rel").symlink_to("sub", target_is_directory=True)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        assert await host.realpath(P(tmp_path / "abs" / "rel")) == P(real.resolve() / "sub")


@async_test
async def test_realpath_resolves_dotdot_after_link(tmp_path: Path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "c").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "a" / "b", target_is_directory=True)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        # ``..`` applies to the link's target, not lexically to ``link``
        assert await host.realpath(P(f"{tmp_path}/link/..")) == P((tmp_path / "a").resolve())
        assert await host.realpath(P(f"{tmp_path}/a/../c")) == P((tmp_path / "c").resolve())


@async_test
async def test_realpath_keeps_missing_tail(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        assert await host.realpath(P(tmp_path / "link" / "new" / "file")) == P(
            (tmp_path / "real").resolve() / "new" / "file")


@pytest.mark.security
@async_test
async def test_realpath_follows_dangling_link(tmp_path: Path) -> None:
    (tmp_path / "dangling").symlink_to(tmp_path / "elsewhere" / "f")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        assert await host.realpath(P(tmp_path / "dangling")) == P(tmp_path.resolve() / "elsewhere" / "f")


@async_test
async def test_realpath_loop_raises(tmp_path: Path) -> None:
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(OSError) as raised:
            await host.realpath(P(tmp_path / "a" / "x"))
        assert raised.value.errno == errno.ELOOP


# rename


@async_test
async def test_rename_moves_file_and_directory(tmp_path: Path) -> None:
    (tmp_path / "f").write_bytes(b"data")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "inner").write_bytes(b"x")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.rename(P(tmp_path / "f"), P(tmp_path / "g"))
        await host.rename(P(tmp_path / "d"), P(tmp_path / "e"))
    assert not (tmp_path / "f").exists() and (tmp_path / "g").read_bytes() == b"data"
    assert not (tmp_path / "d").exists() and (tmp_path / "e" / "inner").read_bytes() == b"x"


@async_test
async def test_rename_refuses_existing_destination(tmp_path: Path) -> None:
    (tmp_path / "src").write_bytes(b"new")
    (tmp_path / "dst").write_bytes(b"old")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(FileExistsError):
            await host.rename(P(tmp_path / "src"), P(tmp_path / "dst"))
    assert (tmp_path / "src").read_bytes() == b"new"
    assert (tmp_path / "dst").read_bytes() == b"old"


@async_test
async def test_rename_overwrite_replaces_destination(tmp_path: Path) -> None:
    (tmp_path / "src").write_bytes(b"new")
    (tmp_path / "dst").write_bytes(b"old")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.rename(P(tmp_path / "src"), P(tmp_path / "dst"), overwrite=True)
    assert not (tmp_path / "src").exists()
    assert (tmp_path / "dst").read_bytes() == b"new"


@pytest.mark.security
@async_test
async def test_rename_moves_link_not_target(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_bytes(b"t")
    (tmp_path / "link").symlink_to(target)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.rename(P(tmp_path / "link"), P(tmp_path / "moved"))
    assert (tmp_path / "moved").is_symlink()
    assert os.readlink(tmp_path / "moved") == str(target)
    assert target.read_bytes() == b"t"


# remove


@async_test
async def test_remove_file(tmp_path: Path) -> None:
    (tmp_path / "f").write_bytes(b"x")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.remove(P(tmp_path / "f"))
    assert not (tmp_path / "f").exists()


@async_test
async def test_remove_directory_needs_recursive(tmp_path: Path) -> None:
    d = tmp_path / "d"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "f").write_bytes(b"x")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(IsADirectoryError):
            await host.remove(P(d))
        assert (d / "sub" / "f").exists()
        await host.remove(P(d), recursive=True)
    assert not d.exists()


@pytest.mark.security
@async_test
async def test_remove_recursive_never_follows_inner_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"k")
    d = tmp_path / "d"
    d.mkdir()
    (d / "to-dir").symlink_to(outside, target_is_directory=True)
    (d / "to-file").symlink_to(outside / "keep")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.remove(P(d), recursive=True)
    assert not d.exists()
    assert (outside / "keep").read_bytes() == b"k"


@pytest.mark.security
@async_test
async def test_remove_link_root_removes_link_only(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"k")
    (tmp_path / "link").symlink_to(outside, target_is_directory=True)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        await host.remove(P(tmp_path / "link"), recursive=True)
    assert not (tmp_path / "link").is_symlink()
    assert (outside / "keep").read_bytes() == b"k"


@async_test
async def test_remove_missing_raises(tmp_path: Path) -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(FileNotFoundError):
            await host.remove(P(tmp_path / "nope"))


@pytest.mark.security
@async_test
async def test_remove_root_refused() -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(ValueError):
            await host.remove(P("/"), recursive=True)
