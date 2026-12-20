"""The socket's file-system checks, its lock, and peer credentials.

Three layers keep other users out: the socket's directory has no group or
other permission bits, the socket itself is 0600, and every peer's user id
is checked on both ends. Every directory above the socket's must belong to
root or this user and, if others can write to it, carry the sticky bit, so
nobody else can rename or replace a directory on the path after it was
checked. The checks run on the resolved path, and that path is what is
bound and connected to.
"""

from __future__ import annotations

import fcntl
import os
import socket as _socket
import stat
import struct
import sys
import tempfile
from pathlib import Path

from kelpye.interfaces.ui.agent import MAX_ANCESTORS, MAX_PEER_COMMAND_BYTES, Peer

_SUN_PATH_MAX = 108 if sys.platform.startswith("linux") else 104
"""``sun_path`` holds this many bytes, counting the terminating NUL."""


def default_socket() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_absolute():
        return Path(runtime) / "kelpye" / "core.sock"
    return Path(tempfile.gettempdir()) / f"kelpye-{os.getuid()}" / "core.sock"


def _check_length(path: Path) -> None:
    if len(os.fsencode(path)) >= _SUN_PATH_MAX:
        raise ValueError(f"socket path is longer than the {_SUN_PATH_MAX - 1} bytes a Unix socket allows: {path}")


def _check_ancestors(directory: Path) -> None:
    uid = os.getuid()
    for parent in directory.parents:
        st = os.stat(parent)
        shared = st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        if st.st_uid not in (0, uid) or (shared and not st.st_mode & stat.S_ISVTX):
            raise PermissionError(f"{parent} can be changed by another user")


def _check_private_dir(directory: Path) -> None:
    st = os.lstat(directory)
    if not stat.S_ISDIR(st.st_mode):
        raise PermissionError(f"{directory} isn't a directory")
    if st.st_uid != os.getuid():
        raise PermissionError(f"{directory} belongs to another user")
    if st.st_mode & 0o077:
        raise PermissionError(f"{directory} has group or other permissions")


def secure_path(socket: Path, *, create: bool) -> Path:
    """The resolved socket path, once its directory and every directory
    above it pass the checks above. With ``create``, a missing directory
    is made with mode 0700 (its parents with the default mode, then
    checked). An existing directory is never chmodded.
    """
    if not socket.is_absolute():
        raise ValueError(f"socket path must be absolute: {socket}")
    directory = socket.parent
    if create:
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
    directory = directory.resolve(strict=True)
    _check_ancestors(directory)
    _check_private_dir(directory)
    path = directory / socket.name
    _check_length(path)
    return path


def check_socket(path: Path) -> None:
    """Raise PermissionError unless ``path`` is a socket owned by this user
    with no group or other permission bits.
    """
    st = os.lstat(path)
    if not stat.S_ISSOCK(st.st_mode):
        raise PermissionError(f"{path} isn't a socket")
    if st.st_uid != os.getuid():
        raise PermissionError(f"{path} belongs to another user")
    if st.st_mode & 0o077:
        raise PermissionError(f"{path} has group or other permissions")


def peer_uid(sock: _socket.socket) -> int:
    """The user id of the process at the other end of a Unix socket.
    Raises OSError where the platform can't tell.
    """
    if hasattr(_socket, "SO_PEERCRED"):  # Linux
        creds = sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, struct.calcsize("iII"))
        return int(struct.unpack("iII", creds)[1])
    if sys.platform == "darwin" or "bsd" in sys.platform:
        # LOCAL_PEERCRED at level SOL_LOCAL (both 1 and 0) gives a struct
        # xucred: cr_version, then cr_uid.
        creds = sock.getsockopt(0, 1, struct.calcsize("IIh16I"))
        return int(struct.unpack_from("II", creds)[1])
    raise OSError("this platform can't report a Unix socket peer's user id")


def _peer_pid(sock: _socket.socket) -> int:
    if hasattr(_socket, "SO_PEERCRED"):  # Linux: struct ucred is pid, uid, gid
        creds = sock.getsockopt(_socket.SOL_SOCKET, _socket.SO_PEERCRED, struct.calcsize("iII"))
        return int(struct.unpack("iII", creds)[0])
    if sys.platform == "darwin":  # LOCAL_PEERPID (2) at level SOL_LOCAL (0)
        return int(struct.unpack("i", sock.getsockopt(0, 2, struct.calcsize("i")))[0])
    raise OSError("this platform can't report a Unix socket peer's process id")


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace")


def _proc_parent(pid: int) -> int:
    # /proc/<pid>/stat: "pid (comm) state ppid ..."; comm may hold spaces and parentheses.
    with open(f"/proc/{pid}/stat", "rb") as f:
        fields = f.read(4096).rpartition(b")")[2].split()
    return int(fields[1])


def _proc_command(pid: int) -> tuple[str, ...]:
    with open(f"/proc/{pid}/cmdline", "rb") as f:
        raw = f.read(MAX_PEER_COMMAND_BYTES).rstrip(b"\0")
    # Replacement characters are longer than the bytes they replace, so cut again.
    text = _text(raw).encode()[:MAX_PEER_COMMAND_BYTES].decode("utf-8", "ignore")
    return tuple(text.split("\0")) if text else ()


def _proc_ancestors(pid: int) -> tuple[int, ...]:
    """``pid``'s parent, its parent and so on up to init, at most
    ``MAX_ANCESTORS``; as far as could be read."""
    out: list[int] = []
    try:
        while len(out) < MAX_ANCESTORS:
            pid = _proc_parent(pid)
            if pid <= 0:
                break
            out.append(pid)
    except (OSError, ValueError, IndexError):
        pass
    return tuple(out)


def peer(sock: _socket.socket) -> Peer | None:
    """The process at the other end of a Unix socket, as far as this
    platform can tell (ui/agent.py ``Peer``), or None if not even its
    process id is known. Never raises.
    """
    try:
        pid = _peer_pid(sock)
    except (OSError, struct.error):
        return None
    cwd: str | None = None
    parent: int | None = None
    command: tuple[str, ...] = ()
    ancestors = _proc_ancestors(pid) if sys.platform.startswith("linux") else None  # Linux's /proc/<pid>/stat
    if os.path.isdir("/proc"):
        try:
            cwd = _text(os.readlink(f"/proc/{pid}/cwd".encode()))
        except OSError:
            pass
        try:
            parent = _proc_parent(pid)
            command = _proc_command(parent)
        except (OSError, ValueError, IndexError):
            pass
    return Peer(pid, cwd, parent, command, ancestors)


def can_check_peers() -> bool:
    return hasattr(_socket, "SO_PEERCRED") or sys.platform == "darwin" or "bsd" in sys.platform


class Listener:
    """A bound, listening socket at a checked path, held under an exclusive
    lock on ``<socket>.lock`` so two cores can't serve the same path.
    """

    def __init__(self, socket: Path) -> None:
        self.path = secure_path(socket, create=True)
        self._lock_fd = os.open(
            self.path.with_name(self.path.name + ".lock"),
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
        )
        try:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise FileExistsError(f"another core is serving at {self.path}") from None
            self._remove_stale()
            self.sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
            try:
                self.sock.bind(str(self.path))
                os.chmod(self.path, 0o600)  # inside a 0700 directory, so nobody could reach it before
                st = os.lstat(self.path)
                self._inode = (st.st_dev, st.st_ino)
                self.sock.listen()
                self.sock.setblocking(False)
            except BaseException:
                self.sock.close()
                raise
        except BaseException:
            os.close(self._lock_fd)
            raise

    def _remove_stale(self) -> None:
        """A socket left by a core that is gone (we hold the lock) is removed;
        anything else at the path is an error.
        """
        try:
            st = os.lstat(self.path)
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            raise FileExistsError(f"{self.path} exists and isn't a socket of ours")
        os.unlink(self.path)

    def close(self) -> None:
        """Remove the socket if it is still ours, then release the lock."""
        try:
            st = os.lstat(self.path)
            if (st.st_dev, st.st_ino) == self._inode:
                os.unlink(self.path)
        except FileNotFoundError:
            pass
        finally:
            self.sock.close()
            os.close(self._lock_fd)
