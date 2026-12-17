"""The Python Shell (runtime/python.py): ``PythonShellImpl``, which the core
owns as ``core.python`` so it, its namespace and its Evaluations survive a
Reload. IPython (ipython.py) is imported and created on first use.

- Each Evaluation is a core task of its actor, so closing that owner (a
  revoked grant, an unloaded Plugin) cancels it. Tasks wait their turn on
  one FIFO lock and run in a copy of the caller's context, acting as the
  actor, with ``EvaluationStarted`` as the Cause in effect.
- Output: ``sys.stdout``/``sys.stderr`` are replaced once, when IPython is
  created, by ``RoutingStream``s that write to the Evaluation in the
  ``_current`` context variable while it is running, else to the stream
  they replaced. A task inherits its creator's context, so a cell's tasks
  write to it while it runs and to the real stream after.
- ``INTERRUPT_SIGNAL``'s handler is installed by ``__init__`` (from the
  main thread) and put back by ``close``; with several cores in one
  process it is installed once and asks each.
- History: console code, one JSON string per line, in
  ``$XDG_STATE_HOME/kelpye/python-history`` (0600, in a 0700 directory),
  rewritten to its newest ``HISTORY_SIZE`` entries when it doubles.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import signal
import sys
import threading
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import nullcontext
from contextvars import ContextVar
from itertools import count
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Any, Literal

from kelpye.implementations.core.owners import Owner, acting, actor, running
from kelpye.implementations.core.registrar import PluginApiImpl, UserApiImpl
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.runtime.python import (
    INTERRUPT_SIGNAL,
    KEPT_EVALUATIONS,
    NAMESPACE,
    Completions,
    Evaluation,
    EvaluationFinished,
    EvaluationStarted,
    Failure,
    Output,
    PythonShell,
    Status,
    Stream,
)

if TYPE_CHECKING:
    from IPython.core.interactiveshell import ExecutionResult

    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.ipython import KelpyeShell
    from kelpye.interfaces.runtime.command import ClientContext
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.ui.view import View

log = logging.getLogger("kelpye.python")

HISTORY_SIZE = 10_000
OUTPUT_INTERVAL = 0.05
"""Seconds between ``watch`` updates for output alone; status changes go at once."""
WATCH_BACKLOG = 10_000
RELOAD_NOTE = "kelpye reloaded its configuration (see *init*); core, api, view, buffer and client were bound again\n"


def state_dir() -> Path:
    """``$XDG_STATE_HOME/kelpye``, by default ``~/.local/state/kelpye``."""
    base = os.environ.get("XDG_STATE_HOME", "")
    return (Path(base) if os.path.isabs(base) else Path.home() / ".local" / "state") / "kelpye"


# --- one Evaluation ---------------------------------------------------------------------


class _Run:
    """An Evaluation as it changes; ``snapshot`` is the frozen form."""

    def __init__(self, shell: PythonShellImpl, number: int, code: str, owner: Owner, view: View | None) -> None:
        self.shell = shell
        self.number = number
        self.code = code
        self.owner = owner
        self.view = view
        self.status: Status = "queued"
        self.task: asyncio.Task[Any] | None = None
        self.interrupted = False
        self._outputs: list[Output] = []
        self._tail_name: Literal["stdout", "stderr"] = "stdout"
        self._tail: list[str] = []  # the trailing Stream, joined on snapshot
        self._snapshot: Evaluation | None = None

    @property
    def running(self) -> bool:
        return self.status == "running"

    @property
    def finished(self) -> bool:
        return self.status not in ("queued", "running")

    def write(self, name: Literal["stdout", "stderr"], text: str) -> None:
        if not text:
            return
        if self._tail and self._tail_name != name:
            self._end_tail()
        self._tail_name = name
        self._tail.append(text)
        self._snapshot = None
        self.shell.output_changed(self)

    def add(self, output: Output) -> None:
        self._end_tail()
        self._outputs.append(output)
        self._snapshot = None
        self.shell.output_changed(self)

    def set_status(self, status: Status) -> None:
        self.status = status
        self._snapshot = None
        self.shell.changed(self)

    def _end_tail(self) -> None:
        if self._tail:
            self._outputs.append(Stream(self._tail_name, "".join(self._tail)))
            self._tail.clear()

    def snapshot(self) -> Evaluation:
        if self._snapshot is None:
            outputs = tuple(self._outputs)
            if self._tail:
                outputs += (Stream(self._tail_name, "".join(self._tail)),)
            self._snapshot = Evaluation(self.number, self.code, self.owner.name, self.owner.label, self.status, outputs)
        return self._snapshot


_current: ContextVar[_Run | None] = ContextVar("kelpye.python.evaluation", default=None)


def _live() -> _Run | None:
    run = _current.get()
    return run if run is not None and run.running else None


class RoutingStream(io.TextIOBase):
    """``sys.stdout``/``sys.stderr``: the running Evaluation in this context, else ``real``."""

    def __init__(self, real: Any, name: Literal["stdout", "stderr"]) -> None:
        self.real = real
        self._name: Literal["stdout", "stderr"] = name

    def write(self, s: str) -> int:
        run = _live()
        if run is None:
            return self.real.write(s)
        if not isinstance(s, str):
            raise TypeError(f"write() argument must be str, not {type(s).__name__}")
        run.write(self._name, s)
        return len(s)

    def flush(self) -> None:
        if _live() is None and not getattr(self.real, "closed", False):
            self.real.flush()

    def writable(self) -> bool:
        return True

    def isatty(self) -> bool:
        return _live() is None and bool(self.real.isatty())

    def fileno(self) -> int:
        return self.real.fileno()  # subprocesses (``!cmd``) write to the real descriptor

    @property
    def encoding(self) -> str:  # type: ignore[bad-override]
        return getattr(self.real, "encoding", None) or "utf-8"


def install_streams() -> None:
    """Route ``sys.stdout``/``sys.stderr`` (idempotent)."""
    if not isinstance(sys.stdout, RoutingStream):
        sys.stdout = RoutingStream(sys.stdout, "stdout")
    if not isinstance(sys.stderr, RoutingStream):
        sys.stderr = RoutingStream(sys.stderr, "stderr")


def uninstall_streams() -> None:
    """Put back what ``install_streams`` replaced, unless it was replaced since."""
    if isinstance(sys.stdout, RoutingStream):
        sys.stdout = sys.stdout.real
    if isinstance(sys.stderr, RoutingStream):
        sys.stderr = sys.stderr.real


# --- INTERRUPT_SIGNAL ---------------------------------------------------------------------

type Interrupt = Callable[[FrameType | None], None]
_interrupts: list[Interrupt] = []
_previous: Any = None


def _dispatch(signum: int, frame: FrameType | None) -> None:
    for handler in list(_interrupts):
        handler(frame)


def add_interrupt(handler: Interrupt) -> Callable[[], None]:
    """Call ``handler`` on ``INTERRUPT_SIGNAL``; returns its removal, which
    puts back the previous handler once none is left. Does nothing off
    the main thread, where signal handlers can't be set."""
    global _previous
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    if not _interrupts:
        _previous = signal.signal(INTERRUPT_SIGNAL, _dispatch)
    _interrupts.append(handler)

    def remove() -> None:
        if handler not in _interrupts:
            return
        _interrupts.remove(handler)
        if not _interrupts and signal.getsignal(INTERRUPT_SIGNAL) is _dispatch:
            signal.signal(INTERRUPT_SIGNAL, _previous if _previous is not None else signal.SIG_DFL)

    return remove


# --- history ---------------------------------------------------------------------------------


class History:
    """Console code across restarts, oldest first in the file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._entries: list[str] | None = None
        self._lines = 0  # lines in the file

    def entries(self) -> list[str]:
        if self._entries is None:
            self._entries = []
            try:
                with open(self.path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        self._lines += 1
                        try:
                            code = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(code, str):
                            self._entries.append(code)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("reading %s failed", self.path, exc_info=True)
            del self._entries[:-HISTORY_SIZE]
        return self._entries

    def add(self, code: str) -> None:
        entries = self.entries()
        entries.append(code)
        del entries[:-HISTORY_SIZE]
        try:
            if self._lines + 1 > 2 * HISTORY_SIZE:
                self._write(entries, rewrite=True)
                self._lines = len(entries)
            else:
                self._write([code], rewrite=False)
                self._lines += 1
        except OSError:
            log.warning("writing %s failed", self.path, exc_info=True)

    def _write(self, codes: Sequence[str], *, rewrite: bool) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.path.with_name(self.path.name + ".new") if rewrite else self.path
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_TRUNC if rewrite else os.O_APPEND)
        fd = os.open(target, flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(fd, 0o600)
            f.write("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in codes))
        if rewrite:
            os.replace(target, self.path)


# --- watching ------------------------------------------------------------------------------


class _Watcher:
    def __init__(self) -> None:
        self.pending: deque[Evaluation] = deque(maxlen=WATCH_BACKLOG)
        self.wake = asyncio.Event()

    def put(self, ev: Evaluation) -> None:
        last = self.pending[-1] if self.pending else None
        if last is not None and (last.number, last.status) == (ev.number, ev.status):
            self.pending[-1] = ev  # only its outputs grew
        else:
            self.pending.append(ev)
        self.wake.set()


# --- the shell -------------------------------------------------------------------------------


class _Api:
    """``api`` in the namespace: the PluginApi of the running Evaluation's
    actor, else of the owner whose code is running, looked up on each use."""

    def __init__(self, shell: PythonShellImpl) -> None:
        object.__setattr__(self, "_shell", shell)

    def __getattr__(self, name: str) -> Any:
        shell: PythonShellImpl = object.__getattribute__(self, "_shell")
        return getattr(shell.registrar(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("api is read-only")

    def __dir__(self) -> list[str]:
        return [n for n in dir(UserApiImpl) if not n.startswith("_")]

    def __repr__(self) -> str:
        return "<api: the PluginApi of the running Evaluation's actor>"


class PythonShellImpl(PythonShell):
    def __init__(self, core: Core) -> None:
        self._core = core
        self.console = core.owner.child("console")
        """``core:console``: the user at the Console. No Owner Label."""
        self._ip: KelpyeShell | None = None
        self._numbers = count(1)
        self._runs: dict[int, _Run] = {}  # active, then the newest KEPT_EVALUATIONS finished
        self._finished: deque[int] = deque()
        self._turn = asyncio.Lock()  # FIFO
        self._running: _Run | None = None
        self._watchers: set[_Watcher] = set()
        self._flushes: dict[int, asyncio.TimerHandle] = {}
        self._reloaded = False
        self._history: History | None = None
        self._remove_interrupt = add_interrupt(self._interrupt)

    # --- PythonShell -----------------------------------------------------------------

    async def evaluate(self, code: str, *, view: View | None = None, console: bool = False) -> Evaluation:
        if not isinstance(code, str):
            raise TypeError("code must be a str")
        owner = self._actor(console)
        if _live() is not None:
            raise RuntimeError("an Evaluation can't start another: they run one at a time")
        run = _Run(self, next(self._numbers), code, owner, view)
        self._runs[run.number] = run
        if console:
            self.history_file().add(code)
        self.changed(run)
        task = self._core.spawn(self._take_turn(run), owner=owner, name=f"python In [{run.number}]")
        run.task = task
        task.add_done_callback(lambda _: self._finish(run, "cancelled", started=None))  # never started
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            self._cancel(run)
            raise
        return run.snapshot()

    def check(self, code: str) -> tuple[Literal["complete", "incomplete", "invalid"], int]:
        from kelpye.implementations.core import ipython

        return ipython.check(self._shell(), code)

    async def complete(self, code: str, cursor: int) -> Completions:
        from kelpye.implementations.core import ipython

        self._actor(console=False)
        if not 0 <= cursor <= len(code):
            raise ValueError(f"cursor {cursor} is outside the code")
        return ipython.complete(self._shell(), code, cursor)

    def cancel(self, number: int) -> bool:
        self._actor(console=False)
        run = self._runs.get(number)
        if run is None or run.finished:
            return False
        self._cancel(run)
        return True

    async def watch(self, since: int = 0) -> AsyncIterator[Evaluation]:
        watcher = _Watcher()
        self._watchers.add(watcher)
        try:
            for run in [r for n, r in self._runs.items() if n > since]:
                yield run.snapshot()
            while True:
                while watcher.pending:
                    yield watcher.pending.popleft()
                watcher.wake.clear()
                await watcher.wake.wait()
        finally:
            self._watchers.discard(watcher)

    def history(self, limit: int = 1000) -> Sequence[str]:
        self._actor(console=False)
        return self.history_file().entries()[::-1][:max(limit, 0)]

    # --- the core's side ------------------------------------------------------------

    def history_file(self) -> History:
        if self._history is None:
            self._history = History(state_dir() / "python-history")
        return self._history

    def reloaded(self) -> None:
        """After each Reload: bind the namespace names again and note it in
        the next Evaluation."""
        if self._ip is not None:
            self._ip.user_ns.update(self._namespace())
            self._reloaded = True

    def close(self) -> None:
        """After the core's tasks have ended: put back what IPython and the
        stream routing changed."""
        self._remove_interrupt()
        for handle in self._flushes.values():
            handle.cancel()
        self._flushes.clear()
        if self._ip is not None:
            from kelpye.implementations.core import ipython

            ip, self._ip = self._ip, None
            ipython.close(ip)
            uninstall_streams()

    def registrar(self) -> PluginApiImpl:
        """What ``api`` resolves to now. Raises RuntimeError outside any
        Evaluation and any owner's code."""
        run = _current.get()
        owner = run.owner if run is not None else running()
        if owner is None:
            raise RuntimeError("api is only usable from an Evaluation or code it started")
        if owner is self.console or owner.is_user:
            return UserApiImpl(self._core, owner, GLOBAL)
        return PluginApiImpl(self._core, owner, GLOBAL)

    def changed(self, run: _Run) -> None:
        if self._watchers:
            snapshot = run.snapshot()
            for w in self._watchers:
                w.put(snapshot)

    def output_changed(self, run: _Run) -> None:
        if not self._watchers or run.number in self._flushes:
            return

        def flush() -> None:
            self._flushes.pop(run.number, None)
            self.changed(run)

        self._flushes[run.number] = asyncio.get_running_loop().call_later(OUTPUT_INTERVAL, flush)

    # --- running ------------------------------------------------------------------------

    def _actor(self, console: bool) -> Owner:
        """Whom an Evaluation runs as (runtime/python.py, Who may evaluate)."""
        a = actor()
        if a is not None and a.agent_session and console:
            raise PermissionError(f"{a.name} is an Agent Session and can't evaluate as the console")
        if console:
            return self.console
        return a if a is not None else self._core.user

    def _shell(self) -> KelpyeShell:
        if self._ip is None:
            from kelpye.implementations.core import ipython

            self._ip = ipython.create(state_dir() / "ipython", self._namespace(), _live)
            install_streams()
        return self._ip

    def _namespace(self) -> dict[str, Any]:
        clients = self._core.clients

        def view() -> View | None:
            """The Evaluation's View, else the most recently focused one."""
            run = _current.get()
            if run is not None and run.view is not None:
                return run.view
            active = clients.active()
            return active.context.view if active is not None else None

        def buffer() -> Buffer | None:
            """The Buffer of ``view()``."""
            v = view()
            return v.buffer if v is not None else None

        def client() -> ClientContext | None:
            """The Client of ``view()``."""
            v = view()
            state = clients.client_of(v.id) if v is not None else None
            return state.context if state is not None else None

        names: dict[str, Any] = {"core": self._core, "api": _Api(self), "view": view, "buffer": buffer,
                                 "client": client}
        assert tuple(names) == NAMESPACE
        return names

    async def _take_turn(self, run: _Run) -> None:
        async with self._turn:
            if not run.finished:
                await self._execute(run)

    async def _execute(self, run: _Run) -> None:
        from kelpye.implementations.core import ipython

        core = self._core
        self._running = run
        token = _current.set(run)
        try:
            with acting(run.owner):
                scope = run.view.scope if run.view is not None else GLOBAL_PATH
                started = core.publish(EvaluationStarted(scope=scope, number=run.number))
                with core.bus.handling(started) if started is not None else nullcontext(), \
                        core.tracer.span("python.eval", owner=run.owner.name, event=started):
                    status: Status = "error"
                    run.set_status("running")
                    try:
                        if self._reloaded:
                            self._reloaded = False
                            run.write("stderr", RELOAD_NOTE)
                        result = await ipython.run(self._shell(), run.code, run.number)
                        status = self._status(run, result)
                    except asyncio.CancelledError:
                        status = "interrupted" if run.interrupted else "cancelled"
                        raise
                    except Exception as e:  # noqa: BLE001 - a broken shell is this Evaluation's failure
                        log.exception("In [%d] failed outside its code", run.number)
                        run.add(Failure(type(e).__name__, str(e), ()))
                    finally:
                        self._finish(run, status, started=started)
        finally:
            _current.reset(token)
            self._running = None

    @staticmethod
    def _status(run: _Run, result: ExecutionResult) -> Status:
        error = result.error_in_exec
        if run.interrupted or isinstance(error, KeyboardInterrupt):
            return "interrupted"
        task = run.task
        if isinstance(error, asyncio.CancelledError) or (task is not None and task.cancelling()):
            return "cancelled"
        if result.error_before_exec is not None or error is not None:
            return "error"
        return "ok"

    def _finish(self, run: _Run, status: Status, *, started: Any) -> None:
        """End ``run`` as ``status`` (once). ``EvaluationFinished`` only
        follows an ``EvaluationStarted``."""
        if run.finished:
            return
        flush = self._flushes.pop(run.number, None)
        if flush is not None:
            flush.cancel()
        run.set_status(status)
        if started is not None:
            self._core.publish(EvaluationFinished(scope=run.view.scope if run.view is not None else GLOBAL_PATH,
                                                  number=run.number, status=status))
        self._finished.append(run.number)
        while len(self._finished) > KEPT_EVALUATIONS:
            self._runs.pop(self._finished.popleft(), None)

    def _cancel(self, run: _Run) -> None:
        if run.status == "queued":
            self._finish(run, "cancelled", started=None)
        if run.task is not None:
            run.task.cancel()

    def _interrupt(self, frame: FrameType | None) -> None:
        """``INTERRUPT_SIGNAL``, in the main thread between two bytecodes."""
        from kelpye.implementations.core import ipython

        run, ip = self._running, self._ip
        if run is None or ip is None or run.task is None:
            return
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if current is run.task and ipython.cell_on_stack(ip, frame):
            raise KeyboardInterrupt
        run.task.get_loop().call_soon_threadsafe(self._interrupt_awaiting, run)

    def _interrupt_awaiting(self, run: _Run) -> None:
        if run is self._running and run.task is not None:
            run.interrupted = True
            run.task.cancel()
