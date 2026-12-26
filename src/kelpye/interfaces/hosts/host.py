"""The Host interface: all file and process access, local or remote.

Plugins never touch the local filesystem or start processes directly. They
go through the Host of the Location they're working on.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Literal, Protocol

from kelpye.interfaces.hosts.location import HostId


class FileKind(StrEnum):
    FILE = "file"
    DIRECTORY = "directory"
    SYMLINK = "symlink"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class FileStat:
    """``kind`` describes the target after symlinks are followed, except in
    ``list_dir``, which reports links as SYMLINK.

    ``sha256`` is set by ``read`` and ``write``, and may be None from ``stat``.
    """

    kind: FileKind
    size: int
    mtime_ns: int
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DirEntry:
    name: str
    stat: FileStat


class ChangeKind(StrEnum):
    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class FsChange:
    path: PurePosixPath
    kind: ChangeKind


class HostError(Exception):
    """Base class for Host failures. ``FileNotFoundError``,
    ``PermissionError`` and ``IsADirectoryError`` are raised as their builtin types.
    """


class WriteConflict(HostError):
    """The file no longer matches the ``expect`` precondition passed to ``write``."""

    def __init__(self, actual: FileStat | None) -> None:
        super().__init__("file changed on disk since it was read")
        self.actual = actual


class FileTooLarge(HostError):
    def __init__(self, size: int) -> None:
        super().__init__(f"file is {size} bytes")
        self.size = size


class HostUnavailable(HostError):
    """The Host isn't configured, or can't be reached right now."""


class Process(Protocol):
    @property
    def pid(self) -> int | None: ...

    async def write_stdin(self, data: bytes) -> None: ...

    async def close_stdin(self) -> None: ...

    def stdout(self) -> AsyncIterator[bytes]: ...

    def stderr(self) -> AsyncIterator[bytes]: ...

    async def wait(self) -> int:
        """Exit status. Negative values mean killed by that signal."""
        ...

    async def kill(self) -> None:
        """Kill the process and everything it started (its process group),
        even after it has exited itself. Returns once it has exited; ``wait``
        then returns a negative status unless it had already exited."""
        ...


class ByteStream(Protocol):
    """A two-way stream of bytes, such as a TCP connection."""

    async def read(self, max_bytes: int) -> bytes:
        """Up to ``max_bytes``; empty at end of stream."""
        ...

    async def write(self, data: bytes) -> None: ...

    async def close_write(self) -> None:
        """Send end of stream (TCP's FIN); ``read`` still works. Calling it
        twice does nothing.
        """
        ...

    async def close(self) -> None:
        """Calling it twice does nothing."""
        ...


PTY_MAX = 4096


@dataclass(frozen=True, slots=True)
class PtySize:
    """A terminal size in character cells. Raises ValueError unless both are
    in 1..PTY_MAX.
    """

    cols: int
    rows: int

    def __post_init__(self) -> None:
        if not (1 <= self.cols <= PTY_MAX and 1 <= self.rows <= PTY_MAX):
            raise ValueError(f"terminal size {self.cols}x{self.rows} isn't within 1..{PTY_MAX}")


@dataclass(frozen=True, slots=True)
class Foreground:
    """What holds a pseudo-terminal's foreground, from ``PtyProcess.foreground``.

    ``busy``: True when a process group other than the spawned process's own
    holds the terminal (a job is running); False when the spawned process's
    group holds it or the process has exited; None when the Host can't tell.
    Callers treat None as busy.

    ``command``: the foreground group leader's process name when ``busy``,
    else None. It's chosen by that process, so it's untrusted display text.
    """

    busy: bool | None
    command: str | None = None


class PtyProcess(Protocol):
    """A process whose controlling terminal is a new pseudo-terminal, in its
    own session. Its output and input are one stream of bytes; Ctrl-C and
    the like are bytes written to it, which the terminal turns into signals.
    """

    @property
    def pid(self) -> int | None:
        """The process's id on this machine, None on another Host."""
        ...

    async def read(self, max_bytes: int) -> bytes:
        """1..``max_bytes`` bytes of output, waiting for some. Empty once the
        process has exited and its output is drained, even if a background
        descendant still holds the terminal open. One reader at a time.

        A reader that stops reading makes the process block on output, so
        nothing is buffered without bound. Raises ValueError if
        ``max_bytes`` < 1.
        """
        ...

    async def write(self, data: bytes) -> None:
        """Send input. Waits while the terminal's input buffer is full,
        without blocking other tasks. Discarded after the process exits.
        """
        ...

    async def resize(self, size: PtySize) -> None:
        """Set the terminal's size; the process is sent SIGWINCH."""
        ...

    async def foreground(self) -> Foreground:
        """Ask the Host what holds the terminal's foreground right now."""
        ...

    async def wait(self) -> int:
        """Exit status; negative means killed by that signal, where the Host
        can tell. Raises HostUnavailable if the Host was lost before the
        status was known.
        """
        ...

    async def kill(self) -> None:
        """Hang up the terminal, as closing a terminal window does, then
        kill the session after a short grace period. Returns once the
        process has exited. Calling it twice does nothing.
        """
        ...


type Expect = FileStat | Literal["absent"] | None


class Host(Protocol):
    """Paths are absolute PurePosixPaths on this Host. Operations never go
    through a shell, and arguments are never interpreted by one.

    After the Host closes, every operation raises HostUnavailable.
    """

    @property
    def id(self) -> HostId: ...

    @property
    def home(self) -> PurePosixPath:
        """The connecting user's home directory on this Host, used to expand ``~``."""
        ...

    async def read(
        self, path: PurePosixPath, *, max_bytes: int | None = None
    ) -> tuple[bytes, FileStat]:
        """Read a regular file (symlinks followed).

        - Raises FileTooLarge, without reading the data, if the file is
          bigger than ``max_bytes``; never reads more than ``max_bytes + 1``
          bytes, even if the file grows.
        - Raises HostError, without blocking, for anything that isn't a
          regular file or directory (a FIFO, socket or device such as
          ``/dev/zero``), and IsADirectoryError for a directory.
        """
        ...

    async def write(
        self, path: PurePosixPath, data: bytes, *, expect: Expect, mode: int | None = None
    ) -> FileStat:
        """Replace the file atomically: write a temp file in the same
        directory, fsync, then rename over the target.

        Symlinks are followed, so their target is written. Permission bits:
        exactly ``mode`` if given, whatever the umask; otherwise an existing
        file's are kept and a new file's follow the umask. Raises ValueError
        for a ``mode`` outside 0..0o777.

        Preconditions, checked against the current file:
        - a FileStat: size, mtime and sha256 must all match;
        - ``"absent"``: the file must not exist;
        - None: no check.

        A failed check raises WriteConflict and leaves the file untouched.
        """
        ...

    async def stat(self, path: PurePosixPath) -> FileStat: ...

    async def realpath(self, path: PurePosixPath) -> PurePosixPath:
        """``path`` with every symlink and ``..`` resolved. Past the longest
        prefix that exists, the rest is kept as written, so a missing file
        never raises. Raises OSError(ELOOP) for a symlink loop.
        """
        ...

    async def mkdir(self, path: PurePosixPath, *, mode: int | None = 0o700) -> None:
        """Create ``path`` and any missing parents. ``path`` ends up a
        directory with exactly ``mode``, even if it already existed; missing
        parents are created with ``mode`` and existing ones are untouched.
        With ``mode`` None what is missing follows the umask, and an
        existing ``path`` is untouched too.

        Raises NotADirectoryError if ``path`` or a parent exists and isn't a
        directory, and ValueError for a ``mode`` outside 0..0o777.
        """
        ...

    async def list_dir(self, path: PurePosixPath) -> Sequence[DirEntry]: ...

    async def rename(self, src: PurePosixPath, dst: PurePosixPath, *, overwrite: bool = False) -> None:
        """Atomically move the file, directory or symlink ``src`` to ``dst``.
        A symlink is moved itself, never its target.

        Without ``overwrite`` an existing ``dst`` is never replaced, even by a
        racing writer: raises FileExistsError. Across filesystems raises
        OSError(EXDEV); it never falls back to copying.
        """
        ...

    async def remove(self, path: PurePosixPath, *, recursive: bool = False) -> None:
        """Remove the file, symlink or directory ``path``.

        Symlinks are never followed, at ``path`` or inside it: a link is
        removed itself, and ``recursive`` deletes only what is under the
        directory. Raises IsADirectoryError for a directory without
        ``recursive``, FileNotFoundError if ``path`` doesn't exist, and
        ValueError for ``/``.
        """
        ...

    async def which(
        self, name: str, *, env: Mapping[str, str] | None = None, exclude: PurePosixPath | None = None
    ) -> PurePosixPath | None:
        """The program ``spawn([name], env=env)`` would run: the first regular,
        executable file called ``name`` on ``PATH``, or None.

        ``PATH`` is the Host's, overridden by ``env``. Relative entries,
        including empty ones and ``.``, are ignored, and so are entries
        whose real path lies within ``exclude``'s, compared on the Host.
        Raises ValueError if ``name`` contains ``/`` or NUL.
        """
        ...

    def watch(self, path: PurePosixPath) -> AsyncIterator[FsChange]:
        """Changes to ``path``, or to its direct children if it's a directory.

        Delivery is best-effort: changes may be merged, and some backends
        poll. Closing the iterator stops the watch.
        """
        ...

    async def spawn(
        self,
        argv: Sequence[str],
        *,
        cwd: PurePosixPath | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Process:
        """Run ``argv[0]`` directly, never through a shell, in a new session
        (so the editor's terminal signals don't reach it). ``env`` adds to
        or overrides the Host's environment.

        Raises ValueError, starting nothing, for an empty ``argv``, a NUL in
        ``argv`` or ``env``, or an ``env`` name that is empty or contains
        ``=``.
        """
        ...

    async def spawn_pty(
        self,
        argv: Sequence[str],
        *,
        size: PtySize,
        cwd: PurePosixPath | None = None,
        env: Mapping[str, str] | None = None,
    ) -> PtyProcess:
        """Run ``argv[0]`` directly, never through a shell, as the leader of
        a new session whose controlling terminal is a new pseudo-terminal of
        ``size``. The process gets only the terminal as stdin, stdout and
        stderr, and no other open files.

        ``cwd`` None means ``home``. ``env`` adds to or overrides the Host's
        environment; the Host adds nothing itself, so callers set ``TERM``.

        Raises as ``spawn`` does for a bad ``argv`` or ``env``, and
        FileNotFoundError or PermissionError if ``argv[0]`` or ``cwd`` can't
        be used. ``close`` kills it.
        """
        ...

    async def connect_tcp(self, port: int) -> ByteStream:
        """Connect to ``port`` on this Host's loopback interface, as seen
        from the Host itself: ``127.0.0.1``, then ``::1``, since some
        development servers listen only on ``::1``. Used for Tunnels.

        Only loopback: a Host can't be used to reach other machines on its
        network. Raises ConnectionRefusedError if nothing is listening, and
        ValueError for a port outside 1-65535.
        """
        ...

    async def close(self) -> None:
        """Close the Host: end its watches, close every stream from
        ``connect_tcp`` and kill its processes, pseudo-terminal ones too. Calling it twice does nothing.
        """
        ...

    async def closed(self) -> str:
        """Wait until the Host closes for any reason, then return the reason.

        A Host is one connection: once this returns, the core treats the
        Host as lost (unless the core closed it) and reconnects through its
        HostFactory, which gives a new Host.
        """
        ...


RECONNECT_DELAYS: tuple[float, ...] = (1.0, 2.0, 5.0, 30.0)
"""Seconds before each attempt to reconnect a lost Host; the last repeats
until it connects, leaves the ``hosts`` Setting, or the core stops."""


class HostFactory(Protocol):
    """Provided by a Plugin for one ``type`` of Host config, e.g. ``"ssh"``.

    ``config`` comes only from the ``hosts`` Setting, which is read globally,
    so directory config files can't define or redirect Hosts. ``connect`` is
    called again, after ``RECONNECT_DELAYS``, when a Host it gave is lost.
    """

    async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host: ...
