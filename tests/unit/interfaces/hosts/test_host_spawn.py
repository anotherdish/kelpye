"""``Host.spawn`` and ``Process`` (hosts/host.py), run on the local Host.

A spawned program starts its own process group, so ``kill`` takes down
whatever it started too (a language server's workers) and the editor's
terminal signals (Ctrl-C) never reach it.
"""

from __future__ import annotations

import asyncio
import os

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
    except FileNotFoundError:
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


@async_test
async def test_child_leads_its_own_session() -> None:
    async with core() as (api, _):
        proc = await (await api.host(LOCAL)).spawn(["/bin/sh", "-c", "sleep 60"])
        try:
            assert proc.pid is not None
            assert os.getsid(proc.pid) == proc.pid != os.getsid(0)
        finally:
            await proc.kill()
