"""``LocalPty``: a ``PtyProcess`` on this machine (Linux and macOS).

Starting the process
    A forked copy of this multi-threaded process must not run Python: a
    lock another thread held at the fork, or an at-fork hook a library
    registered, can deadlock it (CPython warns on ``os.fork`` here). So the
    child is started with ``os.posix_spawn``, which runs no Python, as a
    small fresh interpreter (``_TRAMPOLINE``). Being single-threaded, it can
    safely do what ``posix_spawn`` can't portably: start a session, take the
    terminal as its controlling terminal, change directory and close every
    other file, then ``execvpe`` the program. The request travels over a
    socket, so ``env`` never appears in a command line, and failures come
    back on it as an errno. The socket is close-on-exec, so end of stream
    means the program is running. This costs one interpreter start (about
    20 ms) per terminal.

Input and output
    The master descriptor is non-blocking and close-on-exec, and is driven
    by the event loop's ``add_reader``/``add_writer``. EIO (or end of file)
    on it means nothing holds the terminal open anymore.

Exit
    A pidfd (Linux) or a thread blocked in ``waitid(WNOWAIT)`` notices the
    exit without reaping it; the reap happens on the loop thread. Signals
    are sent only from the loop thread and only while the process is
    unreaped, so its pid (and its process group's id) can't have been
    reused.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import marshal
import os
import signal
import socket
import struct
import sys
import termios
import threading
from collections.abc import Callable, Mapping, Sequence

from kelpye.interfaces.hosts.host import Foreground, PtySize

KILL_GRACE = 1.0
"""Seconds between hanging up the terminal and killing the process group."""

_READ_BYTES = 65536

# Runs in the new process as ``python -I -S -c``. It reads its request from
# fd 3 and, if anything fails, writes "<step>:<errno>" back and exits.
_TRAMPOLINE = """\
import os, signal, marshal
from fcntl import ioctl
os.set_inheritable(3, False)
step = "start"
try:
    data = b""
    while chunk := os.read(3, 65536):
        data += chunk
    argv, env, cwd, tiocsctty = marshal.loads(data)
    step = "setsid"; os.setsid()
    step = "tty"; ioctl(0, tiocsctty, 0)
    step = "cwd"; os.chdir(cwd)
    step = "fds"; os.closerange(4, max(4, os.sysconf("SC_OPEN_MAX")))
    for s in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(s, signal.SIG_DFL)
    step = "exec"; os.execvpe(argv[0], argv, env)
except OSError as e:
    os.write(3, b"%s:%d" % (step.encode(), e.errno or 0))
os._exit(127)
"""

# Dispositions this process may have set to "ignore", which would otherwise
# carry over into the child.
_DEFAULT_SIGNALS = tuple(
    getattr(signal, name)
    for name in ("SIGPIPE", "SIGXFSZ", "SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM", "SIGTSTP",
                 "SIGTTIN", "SIGTTOU", "SIGCHLD", "SIGUSR1", "SIGUSR2", "SIGALRM", "SIGWINCH")
    if hasattr(signal, name)
)


def _winsize(size: PtySize) -> bytes:
    return struct.pack("HHHH", size.rows, size.cols, 0, 0)


def _above_stdio(fd: int) -> int:
    """``fd``, moved above 3 if needed so the child's dup2s onto 0..3 can't clobber it."""
    if fd > 3:
        return fd
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 4)
    os.close(fd)
    return moved


def _status(info: os.waitid_result) -> int:
    """An exit status as ``Process.wait`` reports it: negative for a signal."""
    return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status


async def spawn(argv: Sequence[str], *, size: PtySize, cwd: str, env: Mapping[str, str]) -> LocalPty:
    """Start ``argv`` on a new pseudo-terminal. ``env`` is the whole
    environment. Raises OSError (FileNotFoundError, PermissionError, ...)
    if ``cwd`` or ``argv[0]`` can't be used, with nothing left running.
    """
    loop = asyncio.get_running_loop()
    request = marshal.dumps((
        [os.fsencode(a) for a in argv],
        {os.fsencode(k): os.fsencode(v) for k, v in env.items()},
        os.fsencode(cwd),
        termios.TIOCSCTTY,
    ))
    master, slave = os.openpty()  # both close-on-exec
    try:
        os.set_blocking(master, False)
        attrs = termios.tcgetattr(slave)
        if hasattr(termios, "IUTF8"):
            attrs[0] |= termios.IUTF8
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, _winsize(size))
        slave = _above_stdio(slave)
        ours, theirs_sock = socket.socketpair()
        theirs = theirs_sock.detach()
        try:
            theirs = _above_stdio(theirs)
            pid = os.posix_spawn(
                sys.executable,
                [sys.executable, "-I", "-S", "-c", _TRAMPOLINE],
                {},
                file_actions=[(os.POSIX_SPAWN_DUP2, slave, 0), (os.POSIX_SPAWN_DUP2, slave, 1),
                              (os.POSIX_SPAWN_DUP2, slave, 2), (os.POSIX_SPAWN_DUP2, theirs, 3)],
                setsigmask=(),
                setsigdef=_DEFAULT_SIGNALS,
            )
        except BaseException:
            ours.close()
            raise
        finally:
            os.close(theirs)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)

    pty = LocalPty(pid, master, loop)
    try:
        with ours:
            ours.setblocking(False)
            await loop.sock_sendall(ours, request)
            ours.shutdown(socket.SHUT_WR)
            reply = b""
            while chunk := await loop.sock_recv(ours, 64):
                reply += chunk
    except BaseException:
        pty.abort()
        raise
    if reply:
        pty.abort()
        step, _, code = reply.decode("ascii", "replace").partition(":")
        num = int(code) if code.isdigit() else errno.EIO
        raise OSError(num, os.strerror(num), cwd if step == "cwd" else argv[0])
    return pty


class LocalPty:
    """See ``kelpye.interfaces.hosts.host.PtyProcess``. ``done`` resolves
    once the process is reaped and the terminal closed; ``bytes_in``,
    ``bytes_out``, ``resizes`` and ``killed`` are for the ``host.pty`` span.
    """

    def __init__(self, pid: int, master: int, loop: asyncio.AbstractEventLoop) -> None:
        self._pid = pid  # also its process group and session id
        self._fd = master  # -1 once closed
        self._loop = loop
        self._hup = False  # nothing holds the terminal open
        self._status: int | None = None  # set when reaped
        self._exited: asyncio.Future[int] = loop.create_future()
        self.done: asyncio.Future[None] = loop.create_future()
        self._read_waiter: asyncio.Future[None] | None = None
        self._write_waiter: asyncio.Future[None] | None = None
        self._write_lock = asyncio.Lock()
        self._killing: asyncio.Task[None] | None = None
        self.bytes_in = 0
        self.bytes_out = 0
        self.resizes = 0
        self.killed = False
        self._watch_exit()

    # --- exit ------------------------------------------------------------------

    def _watch_exit(self) -> None:
        try:
            pidfd = os.pidfd_open(self._pid)  # type: ignore[attr-defined]  # Linux only
        except (AttributeError, OSError):
            threading.Thread(target=self._wait_in_thread, name=f"pty {self._pid} exit", daemon=True).start()
            return

        def exited() -> None:
            self._loop.remove_reader(pidfd)
            try:
                info = os.waitid(os.P_PIDFD, pidfd, os.WEXITED)  # type: ignore[attr-defined]
            except ChildProcessError:
                info = None
            finally:
                os.close(pidfd)
            self._reaped(info)

        self._loop.add_reader(pidfd, exited)

    def _wait_in_thread(self) -> None:
        with contextlib.suppress(ChildProcessError):
            os.waitid(os.P_PID, self._pid, os.WEXITED | os.WNOWAIT)
        with contextlib.suppress(RuntimeError):  # the loop closed
            self._loop.call_soon_threadsafe(self._reap)

    def _reap(self) -> None:
        try:
            info = os.waitid(os.P_PID, self._pid, os.WEXITED)
        except ChildProcessError:
            info = None
        self._reaped(info)

    def _reaped(self, info: os.waitid_result | None) -> None:
        # None: something else reaped it, so the status is unknown.
        self._status = _status(info) if info is not None else 255
        self._exited.set_result(self._status)
        self._wake()
        self._check_done()

    def _wake(self) -> None:
        for waiter in (self._read_waiter, self._write_waiter):
            if waiter is not None and not waiter.done():
                waiter.set_result(None)

    def _close(self) -> None:
        """Close the terminal: anything still holding it is hung up."""
        fd, self._fd = self._fd, -1
        if fd >= 0:
            self._loop.remove_reader(fd)
            self._loop.remove_writer(fd)
            self._wake()
            os.close(fd)
            self._check_done()

    def _check_done(self) -> None:
        if self._fd < 0 and self._status is not None and not self.done.done():
            self.done.set_result(None)

    def _signal(self, sig: int) -> None:
        if self._status is None:  # unreaped, so the group id is still ours
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self._pid, sig)

    def abort(self) -> None:
        """Kill it now without waiting; the exit watcher reaps it."""
        self._signal(signal.SIGKILL)
        self._close()

    # --- PtyProcess --------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return self._pid

    async def read(self, max_bytes: int) -> bytes:
        if max_bytes < 1:
            raise ValueError("max_bytes must be at least 1")
        while self._fd >= 0:
            if not self._hup:
                try:
                    data = os.read(self._fd, min(max_bytes, _READ_BYTES))
                except BlockingIOError:
                    data = None
                except OSError as e:
                    if e.errno != errno.EIO:
                        raise
                    data = b""
                if data:
                    self.bytes_out += len(data)
                    return data
                if data == b"":
                    self._hup = True
            if self._status is not None:  # exited, and its output is drained
                self._close()
                break
            await self._wait(self._loop.add_reader, self._loop.remove_reader, writing=False)
        return b""

    async def write(self, data: bytes) -> None:
        async with self._write_lock:
            view = memoryview(data)
            while view and self._fd >= 0 and self._status is None:
                try:
                    n = os.write(self._fd, view)
                except BlockingIOError:
                    await self._wait(self._loop.add_writer, self._loop.remove_writer, writing=True)
                    continue
                except OSError as e:
                    if e.errno == errno.EIO:
                        return
                    raise
                self.bytes_in += n
                view = view[n:]

    async def _wait(self, add: Callable[..., object], remove: Callable[[int], object], *, writing: bool) -> None:
        """Until the master is ready (unless hung up), the process is reaped
        or the terminal closed."""
        waiter = self._loop.create_future()
        fd = self._fd
        watch = writing or not self._hup
        if watch:
            add(fd, lambda: waiter.done() or waiter.set_result(None))
        if writing:
            self._write_waiter = waiter
        else:
            self._read_waiter = waiter
        try:
            await waiter
        finally:
            if writing:
                self._write_waiter = None
            else:
                self._read_waiter = None
            if watch and self._fd == fd:
                remove(fd)

    async def resize(self, size: PtySize) -> None:
        if self._fd >= 0:
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, _winsize(size))
            self.resizes += 1

    async def foreground(self) -> Foreground:
        if self._status is not None or self._fd < 0:
            return Foreground(busy=False)
        try:
            group = os.tcgetpgrp(self._fd)
        except OSError:
            return Foreground(busy=None)
        if group == self._pid:  # a session leader's group id is its pid
            return Foreground(busy=False)
        if group <= 0:
            return Foreground(busy=None)
        return Foreground(busy=True, command=await _command(group))

    async def wait(self) -> int:
        return await asyncio.shield(self._exited)

    async def kill(self) -> None:
        if self._killing is None:
            self._killing = asyncio.ensure_future(self._kill())
        await asyncio.shield(self._killing)

    async def _kill(self) -> None:
        if self._status is None:
            self.killed = True
            self._close()  # the hang-up: SIGHUP to the session leader and the foreground group
            try:
                await asyncio.wait_for(asyncio.shield(self._exited), KILL_GRACE)
            except TimeoutError:
                self._signal(signal.SIGKILL)
                await asyncio.shield(self._exited)
        self._close()


async def _command(group: int) -> str | None:
    """The process name of ``group``'s leader, if it still exists."""
    if sys.platform == "linux":
        try:
            with open(f"/proc/{group}/comm", "rb") as f:
                name = f.read(256)
        except OSError:
            return None
    else:
        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/ps", "-o", "comm=", "-p", str(group),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return None
        try:
            name, _ = await asyncio.wait_for(proc.communicate(), 5)
        except TimeoutError:
            return None
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        name = name.strip().rsplit(b"/", 1)[-1]  # macOS gives the path
    return name.strip().decode("utf-8", "replace") or None
