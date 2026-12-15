"""``FakePty`` (tests/unit/fakes/hosts.py) keeps the ``PtyProcess`` contract the
terminal plugin's tests rely on, so a test passing on the fake means the
same thing as on a real Host.
"""

from __future__ import annotations

import asyncio

import pytest

from kelpye.interfaces.hosts.host import Foreground, PtySize
from tests.unit.fakes.hosts import FakeHost, FakePty, P
from tests.unit.interfaces.harness import async_test

SIZE = PtySize(cols=80, rows=24)


@async_test
async def test_fake_pty_reads_bounded_chunks_then_empty_after_exit() -> None:
    pty = FakePty(SIZE)
    pty.feed(b"hello")
    pty.exit(3)
    assert await pty.read(2) == b"he"
    assert await pty.read(10) == b"llo"
    assert await pty.read(10) == b""
    assert await pty.wait() == 3
    with pytest.raises(ValueError):
        await pty.read(0)


@async_test
async def test_fake_pty_read_waits_for_output() -> None:
    pty = FakePty(SIZE)
    reader = asyncio.create_task(pty.read(10))
    await asyncio.sleep(0)
    assert not reader.done()
    pty.feed(b"x")
    assert await asyncio.wait_for(reader, 1) == b"x"


@async_test
async def test_fake_pty_records_input_and_resizes_and_kill_ends_it() -> None:
    pty = FakePty(SIZE, on_write=lambda p, d: p.feed(d))
    await pty.write(b"ls\r")
    assert (bytes(pty.written), await pty.read(10)) == (b"ls\r", b"ls\r")
    await pty.resize(PtySize(cols=100, rows=30))
    assert pty.resizes == [PtySize(cols=100, rows=30)]
    pty.fg = Foreground(busy=True, command="vim")
    assert await pty.foreground() == Foreground(busy=True, command="vim")
    await pty.kill()
    await pty.kill()
    assert await pty.wait() < 0
    assert await pty.foreground() == Foreground(busy=False)
    await pty.write(b"ignored")
    assert bytes(pty.written) == b"ls\r"


@async_test
async def test_fake_host_spawns_scripted_ptys_and_records_requests() -> None:
    host = FakeHost({"/home": None, "/home/u": None}, ptys={"/bin/sh": FakePty})
    pty = await host.spawn_pty(["/bin/sh", "-i"], size=SIZE, cwd=P("/home/u"), env={"TERM": "xterm-256color"})
    assert host.pty_processes == [pty]
    assert host.spawned_ptys == [(["/bin/sh", "-i"], SIZE, P("/home/u"), {"TERM": "xterm-256color"})]
    with pytest.raises(FileNotFoundError):
        await host.spawn_pty(["/bin/zsh"], size=SIZE)


@async_test
async def test_fake_host_mkdir_and_write_record_modes() -> None:
    host = FakeHost({"/home": None, "/home/u": None})
    await host.mkdir(P("/home/u/.cache/k"))
    await host.write(P("/home/u/.cache/k/s.sh"), b"x", expect="absent", mode=0o600)
    assert host.modes == {P("/home/u/.cache"): 0o700, P("/home/u/.cache/k"): 0o700,
                          P("/home/u/.cache/k/s.sh"): 0o600}
    with pytest.raises(NotADirectoryError):
        await host.mkdir(P("/home/u/.cache/k/s.sh/x"))
