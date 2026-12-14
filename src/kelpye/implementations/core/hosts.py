"""The Host registry and the local Host (WP3, hosts; ADR 0004).

Status: ``LocalHost`` is implemented; ``watch`` polls with ``stat`` every
``POLL_INTERVAL`` seconds. Hosts from the ``hosts`` Setting through
``provide_hosts`` factories are WP3's.

Spans are ``host.<op>`` with only ``kelpye.host``: never paths or arguments.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import stat as stat_mod
import tempfile
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import USER, ScopeKind, ScopeRef
from kelpye.interfaces.hosts.host import (
    ChangeKind,
    DirEntry,
    Expect,
    FileKind,
    FileStat,
    FileTooLarge,
    FsChange,
    Host,
    HostError,
    HostFactory,
    HostUnavailable,
    WriteConflict,
)
from kelpye.interfaces.hosts.location import LOCAL, HostId

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


class HostManager:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._hosts: dict[HostId, Host] = {}
        self._factories: dict[str, list[tuple[HostFactory, Owner]]] = {}

    async def get(self, id: HostId) -> Host:
        host = self._hosts.get(id)
        if host is not None:
            return host
        if id == LOCAL:
            host = LocalHost(self.core)
            self._hosts[id] = host
            self.core.scopes.open(ScopeRef(ScopeKind.HOST, id), lambda: (ScopeRef(ScopeKind.HOST, id), USER, ScopeRef(ScopeKind.DEFAULT)))
            return host
        raise HostUnavailable(f"host {id!r} isn't configured")

    def provide(self, type: str, factory: HostFactory, owner: Owner) -> None:
        stack = self._factories.setdefault(type, [])
        entry = (factory, owner)
        stack.append(entry)
        self.core.scopes.own(owner, USER, lambda: stack.remove(entry))

    async def close(self) -> None:
        hosts, self._hosts = list(self._hosts.values()), {}
        for host in hosts:
            await host.close()


def _kind(st: os.stat_result) -> FileKind:
    if stat_mod.S_ISREG(st.st_mode):
        return FileKind.FILE
    if stat_mod.S_ISDIR(st.st_mode):
        return FileKind.DIRECTORY
    if stat_mod.S_ISLNK(st.st_mode):
        return FileKind.SYMLINK
    return FileKind.OTHER


def _stat(st: os.stat_result, sha256: str | None = None) -> FileStat:
    return FileStat(_kind(st), st.st_size, st.st_mtime_ns, sha256)


def _read(path: str, max_bytes: int | None) -> tuple[bytes, FileStat]:
    """Read a regular file. The file is opened non-blocking and checked with
    ``fstat`` on the open descriptor, so a FIFO, socket or device (``/dev/zero``)
    is refused without blocking or reading forever, and nothing can be swapped
    in between the check and the read. With ``max_bytes`` at most
    ``max_bytes + 1`` bytes are read, whatever the file claims its size is.
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if stat_mod.S_ISDIR(st.st_mode):
            raise IsADirectoryError(path)
        if not stat_mod.S_ISREG(st.st_mode):
            raise HostError(f"{path} isn't a regular file")
        if max_bytes is not None and st.st_size > max_bytes:
            raise FileTooLarge(st.st_size)
        data = f.read() if max_bytes is None else f.read(max_bytes + 1)
        st = os.fstat(fd)
    if max_bytes is not None and len(data) > max_bytes:
        raise FileTooLarge(len(data))
    return data, _stat(st, hashlib.sha256(data).hexdigest())


def _current(path: str) -> FileStat | None:
    try:
        return _read(path, None)[1]
    except FileNotFoundError:
        return None


def _write(path: str, data: bytes, expect: Expect) -> FileStat:
    target = os.path.realpath(path)
    if expect is not None:
        actual = _current(target)
        if expect == "absent":
            if actual is not None:
                raise WriteConflict(actual)
        elif actual is None or (actual.size, actual.mtime_ns, actual.sha256) != (
            expect.size, expect.mtime_ns, expect.sha256  # type: ignore[union-attr]
        ):
            raise WriteConflict(actual)
    directory = os.path.dirname(target)
    try:
        mode: int | None = stat_mod.S_IMODE(os.stat(target).st_mode)
    except FileNotFoundError:
        mode = None
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".kelpye-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    dfd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    return _stat(os.stat(target), hashlib.sha256(data).hexdigest())


POLL_INTERVAL = 1.0
"""Seconds between ``LocalHost.watch`` polls."""


def _snapshot(path: str) -> dict[str, tuple[int, ...]]:
    """What ``watch`` compares: ``""`` for ``path`` itself, plus each direct
    child by name if it's a directory. Empty if it doesn't exist.
    """
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    if not stat_mod.S_ISDIR(st.st_mode):
        return {"": (st.st_size, st.st_mtime_ns, st.st_ino)}
    out: dict[str, tuple[int, ...]] = {"": ()}
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    c = e.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                out[e.name] = (c.st_size, c.st_mtime_ns, c.st_ino)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    return out


def _diff(path: PurePosixPath, before: dict[str, tuple[int, ...]], after: dict[str, tuple[int, ...]]) -> list[FsChange]:
    out = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old != new:
            kind = ChangeKind.CREATED if old is None else ChangeKind.DELETED if new is None else ChangeKind.MODIFIED
            out.append(FsChange(path / name, kind))
    return out


class LocalProcess:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc

    @property
    def pid(self) -> int | None:
        return self._proc.pid

    async def write_stdin(self, data: bytes) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(data)
        await self._proc.stdin.drain()

    async def close_stdin(self) -> None:
        if self._proc.stdin is not None:
            self._proc.stdin.close()

    async def _chunks(self, stream: asyncio.StreamReader | None) -> AsyncIterator[bytes]:
        if stream is None:
            return
        while chunk := await stream.read(65536):
            yield chunk

    def stdout(self) -> AsyncIterator[bytes]:
        return self._chunks(self._proc.stdout)

    def stderr(self) -> AsyncIterator[bytes]:
        return self._chunks(self._proc.stderr)

    async def wait(self) -> int:
        return await self._proc.wait()

    async def kill(self) -> None:
        if self._proc.returncode is None:
            self._proc.kill()
            await self._proc.wait()


class TcpStream:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 on_close: Callable[[TcpStream], None] = lambda _: None) -> None:
        self._reader, self._writer = reader, writer
        self._on_close = on_close
        self._closed = False
        self._eof_sent = False

    async def read(self, max_bytes: int) -> bytes:
        return await self._reader.read(max_bytes)

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def close_write(self) -> None:
        if not self._eof_sent and not self._closed:
            self._eof_sent = True
            if self._writer.can_write_eof():
                self._writer.write_eof()

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._on_close(self)
            self._writer.close()
            with contextlib.suppress(OSError):
                await self._writer.wait_closed()


class LocalHost:
    """This machine. Blocking IO runs in a thread."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._closed: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._processes: set[LocalProcess] = set()
        self._streams: set[TcpStream] = set()

    @property
    def id(self) -> HostId:
        return LOCAL

    @property
    def home(self) -> PurePosixPath:
        return PurePosixPath(Path.home())

    def _span(self, op: str) -> Any:
        if self._closed.done():
            raise HostUnavailable("the local Host is closed")
        return self.core.tracer.span(f"host.{op}", **{"kelpye.host": str(LOCAL)})

    async def read(self, path: PurePosixPath, *, max_bytes: int | None = None) -> tuple[bytes, FileStat]:
        with self._span("read"):
            return await asyncio.to_thread(_read, str(path), max_bytes)

    async def write(self, path: PurePosixPath, data: bytes, *, expect: Expect) -> FileStat:
        with self._span("write"):
            return await asyncio.to_thread(_write, str(path), data, expect)

    async def stat(self, path: PurePosixPath) -> FileStat:
        with self._span("stat"):
            return _stat(await asyncio.to_thread(os.stat, str(path)))

    async def list_dir(self, path: PurePosixPath) -> Sequence[DirEntry]:
        def scan() -> list[DirEntry]:
            out = []
            with os.scandir(str(path)) as it:
                for e in it:
                    st = e.stat(follow_symlinks=False)
                    kind = FileKind.SYMLINK if e.is_symlink() else _kind(st)
                    out.append(DirEntry(e.name, FileStat(kind, st.st_size, st.st_mtime_ns)))
            return out

        with self._span("list-dir"):
            return await asyncio.to_thread(scan)

    async def watch(self, path: PurePosixPath) -> AsyncIterator[FsChange]:
        if self._closed.done():
            raise HostUnavailable("the local Host is closed")
        before = await asyncio.to_thread(_snapshot, str(path))
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            if self._closed.done():
                return
            after = await asyncio.to_thread(_snapshot, str(path))
            for change in _diff(path, before, after):
                yield change
            before = after

    async def spawn(
        self, argv: Sequence[str], *, cwd: PurePosixPath | None = None, env: Mapping[str, str] | None = None
    ) -> LocalProcess:
        if not argv:
            raise ValueError("argv is empty")
        with self._span("spawn"):
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd) if cwd is not None else None,
                env={**os.environ, **env} if env is not None else None,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        p = LocalProcess(proc)
        self._processes.add(p)
        return p

    async def connect_tcp(self, port: int) -> TcpStream:
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"port {port!r} is outside 1-65535")
        with self._span("connect-tcp"):
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError as first:
                try:
                    reader, writer = await asyncio.open_connection("::1", port)
                except OSError:
                    raise first from None
        if self._closed.done():  # closed while connecting
            writer.close()
            raise HostUnavailable("the local Host is closed")
        stream = TcpStream(reader, writer, self._streams.discard)
        self._streams.add(stream)
        return stream

    async def close(self) -> None:
        if self._closed.done():
            return
        self._closed.set_result("closed")
        for stream in list(self._streams):
            await stream.close()
        for p in list(self._processes):
            await p.kill()
        self._processes.clear()

    async def closed(self) -> str:
        return await asyncio.shield(self._closed)
