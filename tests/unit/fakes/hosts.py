"""Test Hosts: ``FakeHost``, an in-memory tree with scripted processes and
pseudo-terminals, and ``RealHost``, a minimal local Host for real-program tests."""

from __future__ import annotations

import asyncio
import errno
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
        self.pid: int | None = None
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
    ``drop`` ends it as a lost connection does: ``closed`` returns its reason.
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
        self.closed_by_core = False
        self._ended = asyncio.Event()
        self._reason = ""

    def drop(self, reason: str = "connection lost") -> None:
        if not self._ended.is_set():
            self._reason = reason
            self._ended.set()

    async def close(self) -> None:
        self.closed_by_core = True
        self.drop("closed")

    async def closed(self) -> str:
        await self._ended.wait()
        return self._reason

    @property
    def id(self) -> HostId:
        return LOCAL

    @property
    def home(self) -> PurePosixPath:
        return P("/home/u")

    def _resolve(self, path: PurePosixPath) -> PurePosixPath:
        """As ``os.path.realpath(strict=ALLOW_MISSING)``: links and ``..``
        resolved component by component, a missing tail kept as written."""
        resolved, todo, hops = P("/"), list(path.parts[1:]), 0
        while todo:
            part = todo.pop(0)
            if part == "..":
                resolved = resolved.parent
                continue
            node = self.tree.get(resolved / part)
            if not isinstance(node, Link):
                resolved = resolved / part
                continue
            hops += 1
            if hops > 40:
                raise OSError(errno.ELOOP, "Too many levels of symbolic links", str(path))
            target = P(node.target)
            if target.is_absolute():
                resolved = P("/")
            todo[:0] = target.parts[1:] if target.is_absolute() else target.parts
        return resolved

    async def realpath(self, path: PurePosixPath) -> PurePosixPath:
        return self._resolve(path)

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

    async def mkdir(self, path: PurePosixPath, *, mode: int | None = 0o700) -> None:
        made = path not in self.tree
        cur = P("/")
        for part in path.parts[1:]:
            cur = cur / part
            node = self.tree.get(cur)
            if cur in self.tree and node is not None:
                raise NotADirectoryError(str(cur))
            if cur not in self.tree:
                self.tree[cur] = None
                self.modes[cur] = 0o755 if mode is None else mode
        if mode is not None or made:
            self.modes[path] = 0o755 if mode is None else mode

    async def write(self, path: PurePosixPath, data: bytes, *, expect: Expect,
                    mode: int | None = None) -> FileStat:
        real = self._resolve(path)
        if self.tree.get(real.parent, b"") is not None and real.parent != P("/"):
            raise FileNotFoundError(str(path.parent))
        self.tree[real] = data
        if mode is not None:
            self.modes[real] = mode
        return FileStat(FileKind.FILE, len(data), 0)

    def _entry(self, path: PurePosixPath) -> PurePosixPath:
        """``path`` with its parent's links followed but not its own."""
        if path == P("/"):
            return path
        return self._resolve(path.parent) / path.name

    def _subtree(self, path: PurePosixPath) -> list[PurePosixPath]:
        return [p for p in self.tree if p == path or path in p.parents]

    async def rename(self, src: PurePosixPath, dst: PurePosixPath, *, overwrite: bool = False) -> None:
        src, dst = self._entry(src), self._entry(dst)
        if src not in self.tree:
            raise FileNotFoundError(str(src))
        if dst in self.tree:
            if not overwrite:
                raise FileExistsError(str(dst))
            if self.tree[dst] is None and self._subtree(dst) != [dst]:
                raise OSError(39, "Directory not empty", str(dst))
            del self.tree[dst]
        for p in self._subtree(src):
            self.tree[dst / p.relative_to(src)] = self.tree.pop(p)
            if p in self.modes:
                self.modes[dst / p.relative_to(src)] = self.modes.pop(p)

    async def remove(self, path: PurePosixPath, *, recursive: bool = False) -> None:
        if path == P("/"):
            raise ValueError("refusing to remove /")
        path = self._entry(path)
        if path not in self.tree:
            raise FileNotFoundError(str(path))
        if self.tree[path] is None and not recursive:
            raise IsADirectoryError(str(path))
        for p in self._subtree(path):  # a Link is a leaf: what it points to is untouched
            del self.tree[p]
            self.modes.pop(p, None)

    async def which(self, name: str, *, env: Mapping[str, str] | None = None,
                    exclude: PurePosixPath | None = None) -> PurePosixPath | None:
        """Files on ``PATH`` (``env``'s, else ``/usr/bin:/bin``) count as
        executable unless ``modes`` says otherwise."""
        if not name or "/" in name or "\0" in name:
            raise ValueError("a program name must be non-empty, without '/' or NUL")
        skip = self._resolve(exclude) if exclude is not None else None
        for directory in (env or {}).get("PATH", "/usr/bin:/bin").split(":"):
            if not directory.startswith("/"):
                continue
            if skip is not None and self._resolve(P(directory)).is_relative_to(skip):
                continue
            candidate = P(directory) / name
            real = self._resolve(candidate)
            if isinstance(self.tree.get(real), bytes) and self.modes.get(real, 0o755) & 0o111:
                return candidate
        return None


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
