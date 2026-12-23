"""The Host registry and the local Host (WP3, hosts).

``LocalHost``'s ``watch`` polls with ``stat`` every ``POLL_INTERVAL``
seconds. Other Hosts come from the ``hosts`` Setting: each config's
``type`` picks the newest ``provide_hosts`` factory for it, which connects
once per HostId, as its Plugin, and again after ``RECONNECT_DELAYS`` when
the Host is lost. The local Host is never lost.

Spans are ``host.<op>`` with only ``kelpye.host``: never paths or arguments;
``host.connect`` also has ``attempt``, 0 for the first connect and counting
up while reconnecting.
Each pseudo-terminal also has a ``host.pty`` span for its whole life, with
counts only: ``bytes_in`` (input written), ``bytes_out`` (output read),
``resizes``, ``exit_status`` and ``killed``.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import hashlib
import itertools
import logging
import os
import secrets
import shutil
import signal
import stat as stat_mod
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core import pty as local_pty
from kelpye.implementations.core.owners import Owner, run_as
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.hosts import host as host_api
from kelpye.interfaces.runtime.events import HostConnected, HostDisconnected
from kelpye.interfaces.ui.notification import Level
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
    PtySize,
    WriteConflict,
)
from kelpye.interfaces.hosts.location import LOCAL, HostId

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


log = logging.getLogger("kelpye.hosts")


class HostManager:
    """Connects each configured Host on first use and keeps it. A lost one
    (its ``closed`` returned without the core closing it) is unavailable,
    raising HostUnavailable, until a reconnect gives a new Host.
    """

    def __init__(self, core: Core) -> None:
        self.core = core
        self._hosts: dict[HostId, Host] = {}
        self._connecting: dict[HostId, asyncio.Task[Host]] = {}
        self._lost: dict[HostId, str] = {}  # reason, while reconnecting
        self._factories: dict[str, list[tuple[HostFactory, Owner]]] = {}

    async def get(self, id: HostId) -> Host:
        host = self._hosts.get(id)
        if host is not None:
            return host
        if id == LOCAL:
            host = LocalHost(self.core)
            self._hosts[id] = host
            return host
        if (reason := self._lost.get(id)) is not None:
            raise HostUnavailable(f"host {id!r} was lost ({reason}) and is reconnecting")
        task = self._connecting.get(id)
        if task is None:
            task = self._connecting[id] = asyncio.ensure_future(self._connect(id))
            task.add_done_callback(lambda _: self._connecting.pop(id, None))
        return await asyncio.shield(task)

    def _config(self, id: HostId) -> Mapping[str, Any] | None:
        config = self.core.settings.get(core_settings.HOSTS).get(id)
        return config if isinstance(config, Mapping) else None

    async def _connect(self, id: HostId, attempt: int = 0) -> Host:
        config = self._config(id)
        if config is None:
            raise HostUnavailable(f"host {id!r} isn't configured")
        stack = self._factories.get(str(config.get("type")))
        if not stack:
            raise HostUnavailable(f"no Plugin provides hosts of type {config.get('type')!r} for {id!r}")
        factory, owner = stack[-1]
        with run_as(owner), self.core.tracer.span(
            "host.connect", owner=owner.name, attempt=attempt, **{"kelpye.host": str(id)}
        ):
            host = await factory.connect(id, config)
        self._hosts[id] = host
        self.core.publish(HostConnected(scope=GLOBAL_PATH, host=id))
        self.core.spawn_detached(self._watch(id, host), name=f"host {id} connection")
        return host

    async def _watch(self, id: HostId, host: Host) -> None:
        try:
            reason = await host.closed()
        except Exception as e:  # noqa: BLE001 - a Host whose closed() fails is as lost
            reason = str(e) or type(e).__name__
        if self._hosts.get(id) is not host:
            return  # the core closed it
        del self._hosts[id]
        self._lost[id] = reason
        self.core.publish(HostDisconnected(scope=GLOBAL_PATH, host=id, reason=reason))
        key = f"host:{id}"
        self.core.notifications.notify(
            self.core.owner, f"Lost host {id} ({reason}); reconnecting", Level.WARNING, key=key)
        try:
            for attempt in itertools.count(1):
                delays = host_api.RECONNECT_DELAYS
                await asyncio.sleep(delays[min(attempt, len(delays)) - 1])
                if self._config(id) is None:
                    return  # removed from the hosts Setting
                try:
                    await self._connect(id, attempt)
                except Exception:  # noqa: BLE001 - try again after the next delay
                    log.info("reconnecting host %s failed", id, exc_info=True)
                    continue
                self.core.notifications.notify(self.core.owner, f"Reconnected host {id}", Level.INFO, key=key)
                return
        finally:
            self._lost.pop(id, None)

    def provide(self, type: str, factory: HostFactory, owner: Owner) -> None:
        stack = self._factories.setdefault(type, [])
        entry = (factory, owner)
        stack.append(entry)
        self.core.scopes.own(owner, GLOBAL, lambda: stack.remove(entry))

    async def close(self) -> None:
        for task in list(self._connecting.values()):
            task.cancel()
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


def _check_mode(mode: int) -> None:
    if isinstance(mode, bool) or not isinstance(mode, int) or not 0 <= mode <= 0o777:
        raise ValueError(f"mode {mode!r} is outside 0..0o777")


def _check_spawn(argv: Sequence[str], env: Mapping[str, str] | None) -> None:
    if not argv:
        raise ValueError("argv is empty")
    if any("\0" in a for a in argv):
        raise ValueError("argv contains NUL")
    for name, value in (env or {}).items():
        if not name or "=" in name or "\0" in name or "\0" in value:
            raise ValueError("an env name is empty or contains '=' or NUL, or a value contains NUL")


def _temp_file(directory: str, mode: int) -> tuple[int, str]:
    """A new file beside the target, created with ``mode`` less the umask."""
    for _ in range(100):
        path = os.path.join(directory, f".kelpye-{secrets.token_hex(8)}")
        try:
            return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode), path
        except FileExistsError:
            continue
    raise FileExistsError(f"no free temporary name in {directory}")


def _write(path: str, data: bytes, expect: Expect, new_mode: int | None) -> FileStat:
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
    mode = new_mode
    if mode is None:
        try:
            mode = stat_mod.S_IMODE(os.stat(target).st_mode)
        except FileNotFoundError:
            pass
    # A new file with no mode given follows the umask, as the kernel applies
    # it at creation. Otherwise the data is written under 0o600 and the
    # final mode set before the rename, so it's never readable more widely.
    fd, tmp = _temp_file(directory, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if mode is not None:
                os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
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


def _mkdir(path: str, mode: int | None) -> None:
    missing: list[str] = []
    cur = path
    while True:
        try:
            st = os.stat(cur)
        except FileNotFoundError:
            parent = os.path.dirname(cur)
            if parent == cur:
                raise
            missing.append(cur)
            cur = parent
            continue
        if not stat_mod.S_ISDIR(st.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), cur)
        break
    for d in reversed(missing):
        try:
            os.mkdir(d, 0o777 if mode is None else mode)  # less the umask: never wider than mode
        except FileExistsError:
            if not os.path.isdir(d):
                raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), d) from None
            continue  # made by someone else meanwhile: leave it alone
        if d != path and mode is not None:
            os.chmod(d, mode)
    if mode is not None:
        os.chmod(path, mode)


_libc = ctypes.CDLL(None, use_errno=True)
_AT_FDCWD = -100
_RENAME_NOREPLACE = 1  # Linux renameat2
_RENAME_EXCL = 0x4  # macOS renamex_np


def _rename_noreplace(src: str, dst: str) -> None:
    """Rename without ever replacing ``dst``, atomically.

    Uses ``renameat2(RENAME_NOREPLACE)`` (Linux) or ``renamex_np(RENAME_EXCL)``
    (macOS). If the filesystem doesn't support either, a file or symlink is
    hard-linked to ``dst`` (``link`` refuses an existing name) and ``src``
    unlinked; a directory can't be moved that way, so the error is raised.
    """
    s, d = os.fsencode(src), os.fsencode(dst)
    if hasattr(_libc, "renameat2"):
        failed = _libc.renameat2(_AT_FDCWD, s, _AT_FDCWD, d, ctypes.c_uint(_RENAME_NOREPLACE)) != 0
        err = ctypes.get_errno()
    elif hasattr(_libc, "renamex_np"):
        failed = _libc.renamex_np(s, d, ctypes.c_uint(_RENAME_EXCL)) != 0
        err = ctypes.get_errno()
    else:
        failed, err = True, errno.ENOSYS
    if not failed:
        return
    if err not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP):
        raise OSError(err, os.strerror(err), src, None, dst)
    if stat_mod.S_ISDIR(os.lstat(src).st_mode):
        raise OSError(err, "this filesystem can't rename a directory without replacing", src, None, dst)
    os.link(src, dst, follow_symlinks=False)
    os.unlink(src)


def _rename(src: str, dst: str, overwrite: bool) -> None:
    if overwrite:
        os.rename(src, dst)
    else:
        _rename_noreplace(src, dst)


def _remove(path: str, recursive: bool) -> None:
    if os.path.normpath(path) == "/":
        raise ValueError("refusing to remove /")
    if not stat_mod.S_ISDIR(os.lstat(path).st_mode):
        os.unlink(path)  # a file, or a symlink itself
        return
    if not recursive:
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), path)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise OSError(errno.ENOTSUP, "no symlink-safe recursive delete on this platform", path)
    shutil.rmtree(path)  # fd-based: never follows a symlink, and refuses a root swapped for one


def _which(name: str, env: Mapping[str, str] | None, exclude: PurePosixPath | None) -> PurePosixPath | None:
    if not name or "/" in name or "\0" in name:
        raise ValueError("a program name must be non-empty, without '/' or NUL")
    search = (env or {}).get("PATH", os.environ.get("PATH", os.defpath))
    skip = PurePosixPath(os.path.realpath(exclude)) if exclude is not None else None
    for directory in search.split(os.pathsep):
        if not os.path.isabs(directory):
            continue  # "", "." and relative entries would depend on the working directory
        if skip is not None and PurePosixPath(os.path.realpath(directory)).is_relative_to(skip):
            continue
        candidate = os.path.join(directory, name)
        try:
            st = os.stat(candidate)
        except OSError:
            continue
        if stat_mod.S_ISREG(st.st_mode) and os.access(candidate, os.X_OK):
            return PurePosixPath(candidate)
    return None


POLL_INTERVAL = 1.0
"""Seconds between ``LocalHost.watch`` polls."""
PIPE_BUFFER = 64 * 1024
"""Bytes of a process's output held unread; past twice this, reading from it pauses."""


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


class _ProcessProtocol(asyncio.subprocess.SubprocessStreamProtocol):
    """Also tells when the process itself has exited: ``Process.wait``
    returns only once its pipes have closed too."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(limit=PIPE_BUFFER, loop=loop)
        self.exited: asyncio.Future[None] = loop.create_future()

    def process_exited(self) -> None:
        super().process_exited()
        if not self.exited.done():
            self.exited.set_result(None)


class LocalProcess:
    def __init__(self, transport: asyncio.SubprocessTransport, protocol: _ProcessProtocol) -> None:
        self._transport = transport
        self._exited = protocol.exited
        self._proc = asyncio.subprocess.Process(transport, protocol, asyncio.get_running_loop())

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
        """SIGKILL the process group, which the child leads (``spawn`` starts a
        new session): its descendants go too, even once the child itself has
        exited, unless they moved to a group of their own.

        Its pipes are then closed, dropping unread output: one that is full,
        or that a descendant left behind still holds, would never close by
        itself. Not before it exits, since closing the transport may reap it
        and lose its status."""
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._proc.pid, signal.SIGKILL)
        self._exited.add_done_callback(lambda _: self._transport.close())  # even if this call is cancelled
        await asyncio.shield(self._exited)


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
        # Each running process or pseudo-terminal, with the task that forgets it once it ends.
        self._processes: dict[LocalProcess, asyncio.Task[None]] = {}
        self._ptys: dict[local_pty.LocalPty, asyncio.Task[None]] = {}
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

    async def write(
        self, path: PurePosixPath, data: bytes, *, expect: Expect, mode: int | None = None
    ) -> FileStat:
        if mode is not None:
            _check_mode(mode)
        with self._span("write"):
            return await asyncio.to_thread(_write, str(path), data, expect, mode)

    async def stat(self, path: PurePosixPath) -> FileStat:
        with self._span("stat"):
            return _stat(await asyncio.to_thread(os.stat, str(path)))

    async def realpath(self, path: PurePosixPath) -> PurePosixPath:
        with self._span("realpath"):  # ALLOW_MISSING: only a missing component is tolerated, so loops raise
            return PurePosixPath(await asyncio.to_thread(os.path.realpath, str(path), strict=os.path.ALLOW_MISSING))

    async def mkdir(self, path: PurePosixPath, *, mode: int | None = 0o700) -> None:
        if mode is not None:
            _check_mode(mode)
        with self._span("mkdir"):
            await asyncio.to_thread(_mkdir, str(path), mode)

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

    async def rename(self, src: PurePosixPath, dst: PurePosixPath, *, overwrite: bool = False) -> None:
        with self._span("rename"):
            await asyncio.to_thread(_rename, str(src), str(dst), overwrite)

    async def remove(self, path: PurePosixPath, *, recursive: bool = False) -> None:
        with self._span("remove"):
            await asyncio.to_thread(_remove, str(path), recursive)

    async def which(
        self, name: str, *, env: Mapping[str, str] | None = None, exclude: PurePosixPath | None = None
    ) -> PurePosixPath | None:
        with self._span("which"):
            return await asyncio.to_thread(_which, name, env, exclude)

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
        _check_spawn(argv, env)
        with self._span("spawn"):
            loop = asyncio.get_running_loop()
            transport, protocol = await loop.subprocess_exec(
                lambda: _ProcessProtocol(loop),
                *argv,
                cwd=str(cwd) if cwd is not None else None,
                env={**os.environ, **env} if env is not None else None,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        p = LocalProcess(transport, protocol)

        async def forget() -> None:
            try:
                await p.wait()
            finally:
                self._processes.pop(p, None)

        self._processes[p] = asyncio.create_task(forget())
        return p

    async def spawn_pty(
        self,
        argv: Sequence[str],
        *,
        size: PtySize,
        cwd: PurePosixPath | None = None,
        env: Mapping[str, str] | None = None,
    ) -> local_pty.LocalPty:
        _check_spawn(argv, env)
        with self._span("spawn-pty"):
            pty = await local_pty.spawn(
                argv, size=size, cwd=str(cwd if cwd is not None else self.home), env={**os.environ, **(env or {})}
            )
        if self._closed.done():  # closed while starting
            await pty.kill()
            raise HostUnavailable("the local Host is closed")
        # Outside ``host.spawn-pty``, so the span's parent is whatever spawned it.
        self._ptys[pty] = asyncio.create_task(self._pty_span(pty))
        return pty

    async def _pty_span(self, pty: local_pty.LocalPty) -> None:
        with self.core.tracer.span("host.pty", **{"kelpye.host": str(LOCAL)}) as span:
            try:
                await pty.done
            finally:
                self._ptys.pop(pty, None)
                span.set("bytes_in", pty.bytes_in)
                span.set("bytes_out", pty.bytes_out)
                span.set("resizes", pty.resizes)
                span.set("killed", pty.killed)
                if pty.done.done():
                    span.set("exit_status", await pty.wait())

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
        await asyncio.gather(*(pty.kill() for pty in list(self._ptys)))

    async def closed(self) -> str:
        return await asyncio.shield(self._closed)
