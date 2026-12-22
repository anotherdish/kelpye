"""``Host.mkdir`` and ``Host.write(mode=)`` (hosts/host.py), run on the local Host.

Shell-integration scripts are uploaded with these into a private directory,
so the modes they set must be exact whatever the umask, and a plain write
must follow the umask like any other program's.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL
from tests.unit.interfaces.harness import async_test, core

P = PurePosixPath


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@contextmanager
def umask(value: int) -> Iterator[None]:
    old = os.umask(value)
    try:
        yield
    finally:
        os.umask(old)


# --- mkdir ---------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_mkdir_creates_missing_parents_with_mode(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "c"
    with umask(0o022):
        async with core() as (api, _):
            await (await api.host(LOCAL)).mkdir(P(target), mode=0o700)
    assert target.is_dir()
    assert [mode(p) for p in (tmp_path / "a", tmp_path / "a" / "b", target)] == [0o700] * 3


@async_test
async def test_mkdir_default_mode_is_private(tmp_path: Path) -> None:
    async with core() as (api, _):
        await (await api.host(LOCAL)).mkdir(P(tmp_path / "d"))
    assert mode(tmp_path / "d") == 0o700


@pytest.mark.security
@async_test
async def test_mkdir_sets_mode_on_an_existing_directory_and_leaves_parents_alone(tmp_path: Path) -> None:
    parent = tmp_path / "p"
    target = parent / "t"
    target.mkdir(parents=True)
    parent.chmod(0o755)
    target.chmod(0o777)
    async with core() as (api, _):
        await (await api.host(LOCAL)).mkdir(P(target), mode=0o700)
    assert (mode(parent), mode(target)) == (0o755, 0o700)


@async_test
async def test_mkdir_without_a_mode_follows_the_umask_and_leaves_existing_alone(tmp_path: Path) -> None:
    there = tmp_path / "there"
    there.mkdir()
    there.chmod(0o711)
    with umask(0o022):
        async with core() as (api, _):
            host = await api.host(LOCAL)
            await host.mkdir(P(there), mode=None)
            await host.mkdir(P(there / "a" / "b"), mode=None)
    assert [mode(p) for p in (there, there / "a", there / "a" / "b")] == [0o711, 0o755, 0o755]


@async_test
async def test_mkdir_over_a_file_raises_not_a_directory(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("x")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(NotADirectoryError):
            await host.mkdir(P(tmp_path / "f"))
        with pytest.raises(NotADirectoryError):
            await host.mkdir(P(tmp_path / "f" / "sub"))


@pytest.mark.parametrize("bad", [-1, 0o1000, 0o4755])
@async_test
async def test_mkdir_mode_outside_permission_bits_raises(bad: int, tmp_path: Path) -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            await (await api.host(LOCAL)).mkdir(P(tmp_path / "d"), mode=bad)
    assert not (tmp_path / "d").exists()


# --- write(mode=) ----------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("mask,want", [(0o022, 0o600), (0o077, 0o644), (0o000, 0o600)])
@async_test
async def test_write_with_mode_sets_exactly_that_mode(mask: int, want: int, tmp_path: Path) -> None:
    f = tmp_path / "f"
    with umask(mask):
        async with core() as (api, _):
            await (await api.host(LOCAL)).write(P(f), b"x", expect="absent", mode=want)
    assert mode(f) == want


@async_test
async def test_write_with_mode_replaces_an_existing_files_mode(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_text("old")
    f.chmod(0o666)
    async with core() as (api, _):
        await (await api.host(LOCAL)).write(P(f), b"new", expect=None, mode=0o600)
    assert (f.read_bytes(), mode(f)) == (b"new", 0o600)


@pytest.mark.parametrize("mask", [0o022, 0o077])
@async_test
async def test_new_file_without_mode_follows_the_umask(mask: int, tmp_path: Path) -> None:
    """Gets the mode any program's new file gets there: the umask, or a
    directory's default ACL where one overrides it."""
    f, plain = tmp_path / "f", tmp_path / "plain"
    with umask(mask):
        os.close(os.open(plain, os.O_CREAT | os.O_WRONLY, 0o666))
        async with core() as (api, _):
            await (await api.host(LOCAL)).write(P(f), b"x", expect="absent")
    assert mode(f) == mode(plain)
    if mode(plain) == 0o666 & ~mask:  # no default ACL in the way
        assert mode(f) == 0o666 & ~mask


@async_test
async def test_existing_file_without_mode_keeps_its_mode(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_text("old")
    f.chmod(0o640)
    with umask(0o077):
        async with core() as (api, _):
            await (await api.host(LOCAL)).write(P(f), b"new", expect=None)
    assert mode(f) == 0o640


@pytest.mark.parametrize("bad", [-1, 0o1000, 0o4755])
@async_test
async def test_write_mode_outside_permission_bits_raises(bad: int, tmp_path: Path) -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            await (await api.host(LOCAL)).write(P(tmp_path / "f"), b"x", expect="absent", mode=bad)
    assert not (tmp_path / "f").exists()
