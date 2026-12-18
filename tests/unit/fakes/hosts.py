"""Test Hosts: ``FakeHost``, an in-memory tree with scripted processes and
pseudo-terminals, and ``RealHost``, a minimal local Host for real-program tests."""

from __future__ import annotations

import asyncio
import os
import stat as st
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import (
    DirEntry,
    Expect,
    FileKind,
    FileStat,
    FileTooLarge,
    Foreground,
    HostError,
    PtySize,
)
from kelpye.interfaces.hosts.location import LOCAL, HostId

P = PurePosixPath


@dataclass
class Link:
    target: str


@dataclass
class FakeProcess:
    chunks: list[bytes] = field(default_factory=list)
    status: int = 0
    stderr_data: bytes = b""
    hang: bool = False  # never finishes stdout until killed
    killed: bool = False
    stdin_closed: bool = False
    _done: asyncio.Event | None = None

    @property
    def pid(self) -> int | None:
        return 1

    async def write_stdin(self, data: bytes) -> None:
        pass

    async def close_stdin(self) -> None:
        self.stdin_closed = True

    async def stdout(self) -> AsyncIterator[bytes]:
        for c in self.chunks:
            await asyncio.sleep(0)
            yield c
        if self.hang:
            self._done = asyncio.Event()
            await self._done.wait()

    async def stderr(self) -> AsyncIterator[bytes]:
        if self.stderr_data:
            yield self.stderr_data

    async def wait(self) -> int:
        return -9 if self.killed else self.status

    async def kill(self) -> None:
        self.killed = True
        if self._done is not None:
            self._done.set()


class FakePty:
    """A scripted ``PtyProcess``. The test queues output with ``feed``, ends
    the process with ``exit``, and sets what ``foreground`` reports; input,
    resizes and kills are recorded. ``on_write`` can answer input (e.g. echo).
    """

    def __init__(self, size: PtySize,
                 on_write: Callable[[FakePty, bytes], None] | None = None) -> None:
        self.size = size
        self.on_write = on_write
        self.written = bytearray()
        self.resizes: list[PtySize] = []
        self.fg = Foreground(busy=False)
        self.killed = False
        self.status: int | None = None
        self._out = bytearray()
        self._changed = asyncio.Event()

    def feed(self, data: bytes) -> None:
        self._out += data
        self._changed.set()

    def exit(self, status: int) -> None:
        if self.status is None:
            self.status = status
        self._changed.set()

    async def read(self, max_bytes: int) -> bytes:
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        while not self._out and self.status is None:
            self._changed.clear()
            await self._changed.wait()
        chunk = bytes(self._out[:max_bytes])
        del self._out[:max_bytes]
        return chunk

    async def write(self, data: bytes) -> None:
        if self.status is not None:
            return
        self.written += data
        if self.on_write is not None:
            self.on_write(self, data)

    async def resize(self, size: PtySize) -> None:
        self.size = size
        self.resizes.append(size)

    async def foreground(self) -> Foreground:
        return Foreground(busy=False) if self.status is not None else self.fg

    async def wait(self) -> int:
        while self.status is None:
            self._changed.clear()
            await self._changed.wait()
        return self.status

    async def kill(self) -> None:
        self.killed = True
        self.exit(-9)


class FakeHost:
    """``tree`` maps absolute paths to bytes (file), None (directory) or Link.
    ``programs`` and ``ptys`` map ``argv[0]`` to a factory for ``spawn`` and
    ``spawn_pty``. ``modes`` records the mode given to ``mkdir`` and ``write``.
    """

    def __init__(self, tree: Mapping[str, bytes | None | Link],
                 programs: Mapping[str, Callable[[], FakeProcess]] | None = None,
                 ptys: Mapping[str, Callable[[PtySize], FakePty]] | None = None) -> None:
        self.tree = {P(k): v for k, v in tree.items()}
        self.programs = dict(programs or {})
        self.ptys = dict(ptys or {})
        self.spawned: list[tuple[list[str], PurePosixPath | None, Mapping[str, str] | None]] = []
        self.spawned_ptys: list[tuple[list[str], PtySize, PurePosixPath | None, Mapping[str, str] | None]] = []
        self.processes: list[FakeProcess] = []
        self.pty_processes: list[FakePty] = []
        self.listed: list[PurePosixPath] = []
        self.modes: dict[PurePosixPath, int] = {}

    @property
    def id(self) -> HostId:
        return LOCAL

    @property
    def home(self) -> PurePosixPath:
        return P("/home/u")

    def _resolve(self, path: PurePosixPath, depth: int = 0) -> PurePosixPath:
        if depth > 40:
            raise HostError("too many links")
        parts = path.parts
        cur = P("/")
        for i, part in enumerate(parts[1:], 1):
            cur = cur / part
            node = self.tree.get(cur)
            if isinstance(node, Link):
                target = P(node.target) if node.target.startswith("/") else cur.parent / node.target
                return self._resolve(target.joinpath(*parts[i + 1:]), depth + 1)
        return cur

    def _kind(self, node: bytes | None | Link) -> FileKind:
        return FileKind.SYMLINK if isinstance(node, Link) else FileKind.DIRECTORY if node is None else FileKind.FILE

    async def stat(self, path: PurePosixPath) -> FileStat:
        real = self._resolve(path)
        if real not in self.tree and real != P("/"):
            raise FileNotFoundError(str(path))
        node = self.tree.get(real)
        return FileStat(self._kind(node), len(node) if isinstance(node, bytes) else 0, 0)

    async def list_dir(self, path: PurePosixPath) -> Sequence[DirEntry]:
        real = self._resolve(path)
        self.listed.append(path)
        if self.tree.get(real, b"") is not None:
            raise NotADirectoryError(str(path))
        out = []
        for p, node in self.tree.items():
            if p.parent == real and p != real:
                size = len(node) if isinstance(node, bytes) else 0
                out.append(DirEntry(p.name, FileStat(self._kind(node), size, 0)))
        return out

    async def read(self, path: PurePosixPath, *, max_bytes: int | None = None) -> tuple[bytes, FileStat]:
        node = self.tree.get(self._resolve(path))
        if not isinstance(node, bytes):
            raise FileNotFoundError(str(path))
        if max_bytes is not None and len(node) > max_bytes:
            raise FileTooLarge(len(node))
        return node, FileStat(FileKind.FILE, len(node), 0)

    async def spawn(self, argv: Sequence[str], *, cwd: PurePosixPath | None = None,
                    env: Mapping[str, str] | None = None) -> FakeProcess:
        self.spawned.append((list(argv), cwd, env))
        make = self.programs.get(argv[0])
        if make is None:
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        proc = make()
        self.processes.append(proc)
        return proc

    async def spawn_pty(self, argv: Sequence[str], *, size: PtySize, cwd: PurePosixPath | None = None,
                        env: Mapping[str, str] | None = None) -> FakePty:
        self.spawned_ptys.append((list(argv), size, cwd, env))
        make = self.ptys.get(argv[0])
        if make is None:
            raise FileNotFoundError(2, "No such file or directory", argv[0])
        pty = make(size)
        self.pty_processes.append(pty)
        return pty

    async def mkdir(self, path: PurePosixPath, *, mode: int = 0o700) -> None:
        cur = P("/")
        for part in path.parts[1:]:
            cur = cur / part
            node = self.tree.get(cur)
            if cur in self.tree and node is not None:
                raise NotADirectoryError(str(cur))
            if cur not in self.tree:
                self.tree[cur] = None
                self.modes[cur] = mode
        self.modes[path] = mode

    async def write(self, path: PurePosixPath, data: bytes, *, expect: Expect,
                    mode: int | None = None) -> FileStat:
        real = self._resolve(path)
        if self.tree.get(real.parent, b"") is not None and real.parent != P("/"):
            raise FileNotFoundError(str(path.parent))
        self.tree[real] = data
        if mode is not None:
            self.modes[real] = mode
        return FileStat(FileKind.FILE, len(data), 0)

    async def rename(self, src: PurePosixPath, dst: PurePosixPath, *, overwrite: bool = False) -> None:
        raise NotImplementedError

    async def remove(self, path: PurePosixPath, *, recursive: bool = False) -> None:
        raise NotImplementedError

    async def which(self, name: str, *, env: Mapping[str, str] | None = None) -> PurePosixPath | None:
        raise NotImplementedError


class _LocalProcess:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc

    @property
    def pid(self) -> int | None:
        return self._proc.pid

    async def write_stdin(self, data: bytes) -> None:
        raise NotImplementedError

    async def close_stdin(self) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.close()

    async def _read(self, s: asyncio.StreamReader | None) -> AsyncIterator[bytes]:
        assert s is not None
        while chunk := await s.read(65536):
            yield chunk

    def stdout(self) -> AsyncIterator[bytes]:
        return self._read(self._proc.stdout)

    def stderr(self) -> AsyncIterator[bytes]:
        return self._read(self._proc.stderr)

    async def wait(self) -> int:
        return await self._proc.wait()

    async def kill(self) -> None:
        if self._proc.returncode is None:
            self._proc.kill()
            await self._proc.wait()


class RealHost:
    """Just enough of a local Host for the real ``rg`` / ``git`` tests."""

    id = LOCAL
    home = P(os.path.expanduser("~"))

    async def stat(self, path: PurePosixPath) -> FileStat:
        s = os.stat(path)
        kind = FileKind.DIRECTORY if st.S_ISDIR(s.st_mode) else FileKind.FILE if st.S_ISREG(s.st_mode) else FileKind.OTHER
        return FileStat(kind, s.st_size, s.st_mtime_ns)

    async def list_dir(self, path: PurePosixPath) -> list[DirEntry]:
        out = []
        for e in os.scandir(path):
            s = e.stat(follow_symlinks=False)
            kind = (FileKind.SYMLINK if e.is_symlink() else FileKind.DIRECTORY if e.is_dir(follow_symlinks=False)
                    else FileKind.FILE if e.is_file(follow_symlinks=False) else FileKind.OTHER)
            out.append(DirEntry(e.name, FileStat(kind, s.st_size, s.st_mtime_ns)))
        return out

    async def read(self, path: PurePosixPath, *, max_bytes: int) -> tuple[bytes, FileStat]:
        with open(path, "rb") as f:
            data = f.read(max_bytes)
        return data, await self.stat(path)

    async def spawn(self, argv: Sequence[str], *, cwd: PurePosixPath | None = None,
                    env: Mapping[str, str] | None = None) -> _LocalProcess:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(cwd) if cwd else None, env={**os.environ, **env} if env else None,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        return _LocalProcess(proc)
