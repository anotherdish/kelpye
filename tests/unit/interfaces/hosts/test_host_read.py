"""``Host.read`` (hosts/host.py): bounded reads of regular files only.

A FIFO or device must be refused without blocking, so previews, find-file
and Buffers.open can't be hung or fed endless data by a special file.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.host import FileKind, FileTooLarge, HostError
from kelpye.interfaces.hosts.location import LOCAL
from tests.unit.interfaces.harness import async_test, core


@async_test
async def test_read_returns_data_and_stat(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_bytes(b"hello")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        data, st = await host.read(PurePosixPath(f))
        assert data == b"hello"
        assert (st.kind, st.size) == (FileKind.FILE, 5)
        assert st.sha256 is not None


@async_test
async def test_read_over_max_bytes_raises_file_too_large(tmp_path: Path) -> None:
    f = tmp_path / "big.txt"
    f.write_bytes(b"x" * 100)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(FileTooLarge) as e:
            await host.read(PurePosixPath(f), max_bytes=10)
        assert e.value.size == 100


@async_test
async def test_read_a_directory_raises_is_a_directory(tmp_path: Path) -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(IsADirectoryError):
            await host.read(PurePosixPath(tmp_path))


@pytest.mark.security
@async_test
async def test_read_a_fifo_raises_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(HostError):
            await asyncio.wait_for(host.read(PurePosixPath(fifo), max_bytes=1024), 2)


@pytest.mark.security
@async_test
async def test_read_a_device_raises_instead_of_reading_forever() -> None:
    if not os.path.exists("/dev/zero"):
        pytest.skip("no /dev/zero")
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(HostError):
            await asyncio.wait_for(host.read(PurePosixPath("/dev/zero")), 2)
