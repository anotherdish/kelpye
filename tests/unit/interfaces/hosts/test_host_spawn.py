"""``Host.spawn`` and ``Process`` (hosts/host.py), run on the local Host.

A spawned program starts its own process group, so ``kill`` takes down
whatever it started too (a language server's workers) and the editor's
terminal signals (Ctrl-C) never reach it.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from kelpye.interfaces.hosts.host import Process
from kelpye.interfaces.hosts.location import LOCAL
from tests.unit.interfaces.harness import async_test, core

TIMEOUT = 10


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie still answers signal 0 until its parent reaps it
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):  # gone before the open, or before the read
        return False


@async_test
async def test_kill_takes_down_the_whole_process_group() -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn(["/bin/sh", "-c", "sleep 60 & echo $!; wait"])
        out = b""
        async for chunk in proc.stdout():
            out += chunk
            if out.endswith(b"\n"):
                break
        grandchild = int(out)
        assert alive(grandchild)
        await proc.kill()
        assert await proc.wait() < 0
        for _ in range(TIMEOUT * 20):
            if not alive(grandchild):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the grandchild outlived kill()")


FILL = """
import os, pathlib, sys, time
os.set_blocking(1, False)
full = 0
while full < 5:  # still full after a while: the editor has stopped reading too
    try:
        os.write(1, b"x" * 65536)
        full = 0
    except BlockingIOError:
        full += 1
        time.sleep(0.02)
pathlib.Path(sys.argv[1]).touch()
time.sleep(60)
"""
"""Writes until nobody takes more, then touches the file it is given."""

HOLD = """
import subprocess, sys, time
p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
print(p.pid, flush=True)
time.sleep(60)
"""
"""Leaves its output open in a process of another group, and prints that one's pid."""


async def exists(path: Path) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not path.exists():
            await asyncio.sleep(0.01)


async def first_line(proc: Process) -> bytes:
    out = b""
    async for chunk in proc.stdout():
        out += chunk
        if out.endswith(b"\n"):
            break
    return out


@async_test
async def test_kill_returns_though_output_was_left_unread(tmp_path: Path) -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn([sys.executable, "-c", FILL, str(tmp_path / "full")])
        await exists(tmp_path / "full")
        await asyncio.wait_for(proc.kill(), TIMEOUT)
        assert await asyncio.wait_for(proc.wait(), TIMEOUT) == -signal.SIGKILL


@async_test
async def test_kill_returns_and_ends_output_though_a_process_of_another_group_holds_it() -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn([sys.executable, "-c", HOLD])
        holder = int(await first_line(proc))
        try:

            async def read_errors() -> None:
                async for _ in proc.stderr():
                    pass

            reading = asyncio.create_task(read_errors())
            await asyncio.sleep(0)
            await asyncio.wait_for(asyncio.gather(proc.kill(), proc.kill()), TIMEOUT)
            await asyncio.wait_for(reading, TIMEOUT)
            assert await asyncio.wait_for(proc.wait(), TIMEOUT) == -signal.SIGKILL
            assert alive(holder)
        finally:
            os.kill(holder, signal.SIGKILL)


@async_test
async def test_a_cancelled_kill_still_lets_the_process_go(tmp_path: Path) -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn([sys.executable, "-c", FILL, str(tmp_path / "full")])
        await exists(tmp_path / "full")
        killing = asyncio.create_task(proc.kill())
        await asyncio.sleep(0)
        killing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await killing
        assert await asyncio.wait_for(proc.wait(), TIMEOUT) == -signal.SIGKILL


@async_test
async def test_child_leads_its_own_session() -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn(["/bin/sh", "-c", "sleep 60"])
        try:
            assert proc.pid is not None
            assert os.getsid(proc.pid) == proc.pid != os.getsid(0)
        finally:
            await proc.kill()
