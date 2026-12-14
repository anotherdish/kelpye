"""The Host interface: all file and process access, local or remote (ADR 0004).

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

    async def kill(self) -> None: ...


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

    async def write(self, path: PurePosixPath, data: bytes, *, expect: Expect) -> FileStat:
        """Replace the file atomically: write a temp file in the same
        directory, fsync, then rename over the target.

        Symlinks are followed, so their target is written. An existing
        file's permission bits are kept.

        Preconditions, checked against the current file:
        - a FileStat: size, mtime and sha256 must all match;
        - ``"absent"``: the file must not exist;
        - None: no check.

        A failed check raises WriteConflict and leaves the file untouched.
        """
        ...

    async def stat(self, path: PurePosixPath) -> FileStat: ...

    async def list_dir(self, path: PurePosixPath) -> Sequence[DirEntry]: ...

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
        """Run ``argv[0]`` directly, never through a shell. ``env`` adds to
        or overrides the Host's environment.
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
        ``connect_tcp`` and kill its processes. Calling it twice does nothing.
        """
        ...

    async def closed(self) -> str:
        """Wait until the Host closes for any reason, then return the reason."""
        ...


class HostFactory(Protocol):
    """Provided by a Plugin for one ``type`` of Host config, e.g. ``"ssh"``.

    ``config`` comes only from USER Scope; Workspace and Host config files
    can't define or redirect Hosts.
    """

    async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host: ...
