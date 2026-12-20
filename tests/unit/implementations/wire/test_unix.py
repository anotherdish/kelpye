"""The socket's file-system checks, its lock and peer credentials
(implementations/wire/unix.py, ui/client.py ``serve`` and ``connect``).
"""

from __future__ import annotations

import os
import shutil
import socket
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from kelpye.implementations.wire import unix
from kelpye.interfaces.ui.agent import MAX_ANCESTORS
from kelpye.interfaces.ui.client import connect, default_socket, serve, start_core
from tests.unit.interfaces.harness import async_test

pytestmark = pytest.mark.security


@pytest.fixture
def short() -> Iterator[Path]:
    """A private directory with a path short enough for ``sun_path``."""
    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_default_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1")
    assert default_socket() == Path("/run/user/1/kelpye/core.sock")
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert default_socket() == Path(tempfile.gettempdir()) / f"kelpye-{os.getuid()}" / "core.sock"


def test_the_directory_is_made_private_and_the_socket_0600(short: Path) -> None:
    listener = unix.Listener(short / "run" / "core.sock")
    try:
        assert mode(short / "run") == 0o700
        assert mode(listener.path) == 0o600
        unix.check_socket(listener.path)
    finally:
        listener.close()
    assert not listener.path.exists()


def test_a_directory_others_can_read_is_refused(short: Path) -> None:
    (short / "run").mkdir(mode=0o755)
    os.chmod(short / "run", 0o755)
    with pytest.raises(PermissionError):
        unix.Listener(short / "run" / "core.sock")
    assert mode(short / "run") == 0o755  # never chmodded


def test_a_symlinked_directory_is_checked_where_it_leads(short: Path) -> None:
    (short / "real").mkdir(mode=0o755)
    os.chmod(short / "real", 0o755)
    (short / "link").symlink_to(short / "real")
    with pytest.raises(PermissionError):
        unix.Listener(short / "link" / "core.sock")


def test_a_directory_of_another_user_is_refused(short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (short / "run").mkdir(mode=0o700)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    with pytest.raises(PermissionError):
        unix.secure_path(short / "run" / "core.sock", create=False)


def test_a_parent_others_can_write_without_the_sticky_bit_is_refused(short: Path) -> None:
    (short / "open").mkdir()
    os.chmod(short / "open", 0o777)
    with pytest.raises(PermissionError, match="another user"):
        unix.Listener(short / "open" / "run" / "core.sock")


def test_relative_and_overlong_paths_are_refused(short: Path) -> None:
    with pytest.raises(ValueError):
        unix.secure_path(Path("core.sock"), create=False)
    with pytest.raises(ValueError):
        unix.Listener(short / ("x" * 120))


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_something_other_than_a_socket_is_left_alone(short: Path, kind: str) -> None:
    path = short / "core.sock"
    if kind == "file":
        path.write_text("keep")
    else:
        path.symlink_to(short / "elsewhere")
    with pytest.raises(FileExistsError):
        unix.Listener(path)
    assert path.is_symlink() or path.read_text() == "keep"
    with pytest.raises(PermissionError):
        unix.check_socket(path)


def test_a_second_listener_is_refused_and_the_first_still_works(short: Path) -> None:
    first = unix.Listener(short / "core.sock")
    try:
        with pytest.raises(FileExistsError):
            unix.Listener(short / "core.sock")
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(first.path))
    finally:
        first.close()


def test_a_stale_socket_is_replaced(short: Path) -> None:
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(str(short / "core.sock"))
    stale.close()  # left behind, as by a core that crashed
    unix.Listener(short / "core.sock").close()


def test_close_removes_only_its_own_socket(short: Path) -> None:
    listener = unix.Listener(short / "core.sock")
    listener.path.unlink()
    other = socket.socket(socket.AF_UNIX)
    other.bind(str(listener.path))
    try:
        listener.close()
        assert listener.path.exists()
    finally:
        other.close()


def test_a_socket_others_can_reach_is_refused(short: Path) -> None:
    listener = unix.Listener(short / "core.sock")
    try:
        os.chmod(listener.path, 0o666)
        with pytest.raises(PermissionError):
            unix.check_socket(listener.path)
    finally:
        listener.close()


def test_peer_uid() -> None:
    a, b = socket.socketpair(socket.AF_UNIX)
    with a, b:
        assert unix.peer_uid(a) == os.getuid()


@async_test
async def test_connect_refuses_a_socket_others_can_reach() -> None:
    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = await start_core(config_dir=None)
    server = await serve(core, d / "core.sock")
    try:
        os.chmod(server.socket, 0o666)
        with pytest.raises(PermissionError):
            await connect(server.socket)
        os.chmod(server.socket, 0o600)
        os.chmod(d, 0o750)
        with pytest.raises(PermissionError):
            await connect(server.socket)
    finally:
        os.chmod(d, 0o700)
        await server.close()
        await core.close()
        shutil.rmtree(d, ignore_errors=True)


# --- the peer process -----------------------------------------------------------------


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_the_peer_is_found_from_the_kernel_and_the_process_table() -> None:
    a, b = socket.socketpair()
    with a, b:
        peer = unix.peer(a)
    assert peer is not None
    assert (peer.pid, peer.parent_pid, peer.cwd) == (os.getpid(), os.getppid(), os.getcwd())
    assert peer.parent_command  # this test runner's parent


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's /proc ancestry")
def test_the_peers_ancestors_are_its_parent_chain_bounded() -> None:
    a, b = socket.socketpair()
    with a, b:
        peer = unix.peer(a)
    assert peer is not None and peer.ancestors is not None
    assert peer.ancestors[0] == os.getppid() and len(peer.ancestors) <= MAX_ANCESTORS
    assert peer.pid not in peer.ancestors


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux's /proc ancestry")
def test_ancestors_stop_at_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unix, "MAX_ANCESTORS", 1)
    a, b = socket.socketpair()
    with a, b:
        peer = unix.peer(a)
    assert peer is not None and peer.ancestors == (os.getppid(),)


def test_without_linux_proc_ancestry_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unix.sys, "platform", "darwin")
    a, b = socket.socketpair()
    with a, b:
        peer = unix.peer(a)
    assert peer is None or peer.ancestors is None


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc")
def test_the_parent_command_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(unix, "MAX_PEER_COMMAND_BYTES", 10)
    a, b = socket.socketpair()
    with a, b:
        peer = unix.peer(a)
    assert peer is not None and len("\0".join(peer.parent_command).encode()) <= 10


def test_an_unknown_peer_is_none_and_never_raises() -> None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.close()
    assert unix.peer(sock) is None
