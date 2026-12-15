"""``Host.spawn_pty`` and ``PtyProcess`` (hosts/host.py), run on the local Host.

The terminal plugin relies on these to behave the same on every Host: no
shell in between, one merged byte stream, bounded reads, a kill that takes
the whole session down, and ``foreground`` telling a running job from an
idle shell.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.host import PTY_MAX, Host, HostUnavailable, PtyProcess, PtySize
from kelpye.interfaces.hosts.location import LOCAL
from tests.unit.interfaces.harness import async_test, core

SIZE = PtySize(cols=80, rows=24)
PY = sys.executable
TIMEOUT = 10


def py(code: str, *args: str) -> list[str]:
    return [PY, "-c", code, *args]


async def read_until(pty: PtyProcess, done: Callable[[bytes], bool]) -> bytes:
    """Read until ``done(output)`` or end of output; fail after TIMEOUT."""
    out = b""

    async def go() -> bytes:
        nonlocal out
        while not done(out):
            chunk = await pty.read(4096)
            if not chunk:
                break
            out += chunk
        return out

    return await asyncio.wait_for(go(), TIMEOUT)


async def read_all(pty: PtyProcess) -> bytes:
    return await read_until(pty, lambda _: False)


async def until(check: Callable[[], object], what: str) -> None:
    for _ in range(TIMEOUT * 20):
        if await check() if asyncio.iscoroutinefunction(check) else check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


# --- the terminal ------------------------------------------------------------


@async_test
async def test_child_runs_on_a_terminal_of_the_given_size() -> None:
    code = "import os; print([os.isatty(f) for f in (0, 1, 2)], tuple(os.get_terminal_size()))"
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py(code), size=PtySize(cols=100, rows=30))
        out = await read_all(pty)
        assert b"[True, True, True] (100, 30)" in out
        assert await pty.wait() == 0


@pytest.mark.security
@async_test
async def test_child_has_only_the_terminal_open() -> None:
    code = (
        "import os\n"
        "def is_open(fd):\n"
        "    try: os.fstat(fd); return True\n"
        "    except OSError: return False\n"
        "print('open', [fd for fd in range(256) if is_open(fd)])"
    )
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py(code), size=SIZE)
        assert b"open [0, 1, 2]" in await read_all(pty)


@pytest.mark.security
@async_test
async def test_arguments_never_go_through_a_shell() -> None:
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(
            py("import sys; print('arg', sys.argv[1])", "$HOME;`id`"), size=SIZE
        )
        assert b"arg $HOME;`id`" in await read_all(pty)


@async_test
async def test_env_adds_to_the_host_environment_and_cwd_applies(tmp_path: Path) -> None:
    code = "import os; print('env', os.environ['KELPYE_T'], 'path' in {k.lower() for k in os.environ}, os.getcwd())"
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(
            py(code), size=SIZE, cwd=PurePosixPath(tmp_path), env={"KELPYE_T": "x y"}
        )
        out = await read_all(pty)
        assert f"env x y True {os.path.realpath(tmp_path)}".encode() in out


@async_test
async def test_cwd_none_means_home() -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        pty = await host.spawn_pty(py("import os; print('cwd', os.getcwd())"), size=SIZE)
        assert f"cwd {os.path.realpath(host.home)}".encode() in await read_all(pty)


# --- bad requests ------------------------------------------------------------


def touch(marker: Path) -> str:
    return f"open({str(marker)!r}, 'w')"


BAD_SPAWNS: list[tuple[str, Callable[[Path], tuple[list[str], dict[str, str] | None]]]] = [
    ("empty argv", lambda m: ([], None)),
    ("NUL in argv", lambda m: ([PY, "-c", touch(m), "a\0b"], None)),
    ("NUL in env value", lambda m: ([PY, "-c", touch(m)], {"A": "b\0"})),
    ("empty env name", lambda m: ([PY, "-c", touch(m)], {"": "b"})),
    ("= in env name", lambda m: ([PY, "-c", touch(m)], {"A=B": "c"})),
]


@pytest.mark.security
@pytest.mark.parametrize("case", [b[1] for b in BAD_SPAWNS], ids=[b[0] for b in BAD_SPAWNS])
@async_test
async def test_bad_argv_or_env_raises_value_error_and_starts_nothing(
    case: Callable[[Path], tuple[list[str], dict[str, str] | None]], tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    argv, env = case(marker)
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(ValueError):
            await host.spawn_pty(argv, size=SIZE, env=env)
        with pytest.raises(ValueError):
            await host.spawn(argv, env=env)
        await asyncio.sleep(0.2)
        assert not marker.exists()


@pytest.mark.parametrize("cols,rows", [(0, 24), (80, 0), (PTY_MAX + 1, 24), (80, PTY_MAX + 1), (-1, -1)])
def test_pty_size_outside_range_raises(cols: int, rows: int) -> None:
    with pytest.raises(ValueError):
        PtySize(cols=cols, rows=rows)


def test_pty_size_bounds_are_allowed() -> None:
    PtySize(cols=1, rows=1)
    PtySize(cols=PTY_MAX, rows=PTY_MAX)


@async_test
async def test_missing_program_or_cwd_raises_file_not_found(tmp_path: Path) -> None:
    async with core() as (api, _):
        host = await api.host(LOCAL)
        with pytest.raises(FileNotFoundError):
            await host.spawn_pty([str(tmp_path / "nope")], size=SIZE)
        with pytest.raises(FileNotFoundError):
            await host.spawn_pty(py("print(1)"), size=SIZE, cwd=PurePosixPath(tmp_path / "nope"))


# --- output, input and exit ----------------------------------------------------


@async_test
async def test_read_returns_at_most_max_bytes_then_empty_after_exit() -> None:
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py("print('x' * 5000)"), size=SIZE)
        out = b""
        while chunk := await asyncio.wait_for(pty.read(7), TIMEOUT):
            assert 1 <= len(chunk) <= 7
            out += chunk
        assert out.count(b"x") == 5000
        assert await asyncio.wait_for(pty.read(7), TIMEOUT) == b""
        with pytest.raises(ValueError):
            await pty.read(0)


@pytest.mark.parametrize("argv,status", [
    (py("pass"), 0),
    (py("raise SystemExit(3)"), 3),
    (py("import os, signal; os.kill(os.getpid(), signal.SIGTERM)"), -signal.SIGTERM),
])
@async_test
async def test_wait_returns_the_exit_status(argv: list[str], status: int) -> None:
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(argv, size=SIZE)
        await read_all(pty)
        assert await asyncio.wait_for(pty.wait(), TIMEOUT) == status


@async_test
async def test_read_ends_when_the_process_exits_though_a_background_child_holds_the_terminal(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "pid"
    holder = "import signal, time; signal.signal(signal.SIGHUP, signal.SIG_IGN); time.sleep(30)"
    code = (
        "import subprocess, sys\n"
        f"p = subprocess.Popen([sys.executable, '-c', {holder!r}])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('bye')"
    )
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py(code), size=SIZE)
        try:
            assert b"bye" in await read_all(pty)
            assert await asyncio.wait_for(pty.wait(), TIMEOUT) == 0
        finally:
            if pidfile.exists():
                try:
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass


@async_test
async def test_write_reaches_the_child() -> None:
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py("print('got', input())"), size=SIZE)
        await pty.write(b"hello\r")
        assert b"got hello" in await read_all(pty)


@async_test
async def test_ctrl_c_written_to_the_terminal_interrupts_the_child() -> None:
    sleep = shutil.which("sleep")
    assert sleep
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty([sleep, "30"], size=SIZE)
        await pty.write(b"\x03")
        assert await asyncio.wait_for(pty.wait(), TIMEOUT) == -signal.SIGINT


@async_test
async def test_write_after_exit_is_discarded() -> None:
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py("pass"), size=SIZE)
        await read_all(pty)
        await pty.wait()
        await pty.write(b"ignored\r")


@async_test
async def test_a_write_the_child_doesnt_read_doesnt_stall_other_tasks() -> None:
    sleep = shutil.which("sleep")
    assert sleep
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty([sleep, "30"], size=SIZE)
        writer = asyncio.create_task(pty.write(b"x" * (1 << 20)))
        await asyncio.wait_for(asyncio.sleep(0.05), 1)  # the loop is still running
        await pty.kill()
        await asyncio.wait_for(writer, TIMEOUT)


@async_test
async def test_resize_sends_sigwinch_with_the_new_size() -> None:
    code = (
        "import os, signal, sys\n"
        "signal.signal(signal.SIGWINCH, lambda *_: (print('winch', tuple(os.get_terminal_size())), sys.exit(0)))\n"
        "print('ready', flush=True)\n"
        "signal.pause()"
    )
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py(code), size=SIZE)
        await read_until(pty, lambda o: b"ready" in o)
        await pty.resize(PtySize(cols=120, rows=40))
        assert b"winch (120, 40)" in await read_all(pty)


# --- kill and close ------------------------------------------------------------


@async_test
async def test_kill_takes_down_the_whole_session_and_is_idempotent(tmp_path: Path) -> None:
    pidfile = tmp_path / "pid"
    code = (
        "import subprocess, sys\n"
        "p = subprocess.Popen(['sleep', '30'])\n"
        f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        "print('ready', flush=True)\n"
        "p.wait()"
    )
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(py(code), size=SIZE)
        await read_until(pty, lambda o: b"ready" in o)
        grandchild = int(pidfile.read_text())
        await asyncio.wait_for(pty.kill(), TIMEOUT)
        await asyncio.wait_for(pty.kill(), TIMEOUT)
        assert await asyncio.wait_for(pty.read(4096), TIMEOUT) == b""
        assert await asyncio.wait_for(pty.wait(), TIMEOUT) < 0

        def gone() -> bool:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                return True
            return False

        await until(gone, "the grandchild to die")


@async_test
async def test_closing_the_host_kills_its_terminals() -> None:
    sleep = shutil.which("sleep")
    assert sleep
    async with core() as (api, _):
        host: Host = await api.host(LOCAL)
        pty = await host.spawn_pty([sleep, "30"], size=SIZE)
        await host.close()
        assert await asyncio.wait_for(pty.wait(), TIMEOUT) < 0
        with pytest.raises(HostUnavailable):
            await host.spawn_pty([sleep, "30"], size=SIZE)


# --- foreground ----------------------------------------------------------------


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash for job control")
@async_test
async def test_foreground_tells_a_running_job_from_an_idle_shell() -> None:
    bash = shutil.which("bash")
    assert bash
    async with core() as (api, _):
        pty = await (await api.host(LOCAL)).spawn_pty(
            [bash, "--norc", "--noprofile", "-i"], size=SIZE, env={"PS1": "$ "}
        )
        await read_until(pty, lambda o: o.rstrip().endswith(b"$"))
        assert (await pty.foreground()).busy is False

        await pty.write(b"sleep 30\r")

        async def busy() -> bool:
            return (await pty.foreground()).busy is True

        await until(busy, "sleep to hold the foreground")
        assert (await pty.foreground()).command == "sleep"

        await pty.write(b"\x03")
        await pty.write(b"sleep 2 &\r")  # a background job leaves the shell idle

        async def idle() -> bool:
            return (await pty.foreground()).busy is False

        await until(idle, "the shell to hold the foreground again")
        assert (await pty.foreground()).command is None

        await pty.write(b"exit\r")
        await asyncio.wait_for(pty.wait(), TIMEOUT)
        assert (await pty.foreground()).busy is False
