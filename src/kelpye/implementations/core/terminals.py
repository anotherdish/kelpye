"""Live terminals (``runtime/terminal.py``): each one's pseudo-terminal, the
engine over its output, its Buffer and the Embed Views of it draw.

Output: one task reads the ``PtyProcess``, feeds the engine and acts on what
the program asked for; screens are shown at most once per ``FRAME_SECONDS``,
the newest winning. Input: keys, pastes and replies queue (at most
``MAX_INPUT_BYTES``) for one writer task, so a program that stops reading
can't block the editor. Every queue and record list is bounded.

Its tasks are the core's, with no actor: nothing a program sends is ever
attributed to whoever started it, and no Plugin's going away stops them.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import socket
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from kelpye.implementations.core.embeds import TerminalEmbedImpl, TermLine, term_line
from kelpye.implementations.core.implementations.terminal.capture import Capture
from kelpye.implementations.core.implementations.terminal.par_term import FACTORY
from kelpye.implementations.core.interfaces.terminal_engine import (
    ClipboardRead,
    ClipboardWrite,
    Cwd,
    EngineEvent,
    Mark,
    Reply,
    TerminalEngine,
    Title,
)
from kelpye.implementations.core.owners import actor, run_as, session_of
from kelpye.interfaces.hosts.host import Foreground, HostUnavailable, PtyProcess, PtySize
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent import DetachReason
from kelpye.interfaces.runtime.events import TerminalEnded
from kelpye.interfaces.runtime.terminal import (
    MAX_CLIPBOARD_BYTES,
    MAX_HISTORY,
    CommandRecord,
    Launch,
    RunResult,
    Snapshot,
    TerminalClipboard,
    TerminalState,
    display,
)
from kelpye.interfaces.text.buffer_type import TERMINAL, BufferType
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.embed import Terminal, TerminalHandler, TermScreen
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye.interfaces.ui.visit import TERMINAL_ENV

if TYPE_CHECKING:
    from kelpye.implementations.core.agents import LiveSession
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl
    from kelpye.interfaces.runtime.agent_sessions import SessionId
    from kelpye.interfaces.text.buffer import Buffer

log = logging.getLogger("kelpye.terminals")

FRAME_SECONDS = 0.016
READ_BYTES = 65536
MAX_INPUT_BYTES = 4 * 1024 * 1024  # input queued for a program that isn't reading
MAX_CWD = 4096
MAX_COMMAND = 8192  # characters of a command line kept in a CommandRecord
DEFAULT_SIZE = (120, 40)  # until a View reports its size
PROMPT_SETTLE = 0.3  # seconds a prompt start (OSC 133 A) waits for its end (B)

# Device attributes, cursor position, mode and colour queries. "keyboard" and
# "other" replies are never sent; nor are palette (OSC 4) replies, since the
# engine's palette holds sentinel colours, not the theme's.
_SENT_REPLIES = frozenset({"device-attributes", "cursor-position", "mode", "colour"})


def _sendable(reply: Reply) -> bool:
    if reply.query not in _SENT_REPLIES:
        return False
    return not (reply.query == "colour" and reply.data.startswith(b"\x1b]4;"))


def _clipboard_reply(text: str) -> bytes:
    """OSC 52's answer: ``text`` cut to ``MAX_CLIPBOARD_BYTES`` at a character
    boundary, base64."""
    data = text.encode("utf-8", "replace")[:MAX_CLIPBOARD_BYTES]
    data = data.decode("utf-8", "ignore").encode()
    return b"\x1b]52;c;" + base64.b64encode(data) + b"\x1b\\"


@dataclass(slots=True)
class _Record:
    id: int
    cwd: str | None
    command: str
    started_ms: int
    t0: float
    first: int
    last: int | None = None
    exit_code: int | None = None
    duration_ms: int | None = None
    gone: bool = False  # an earlier program's: its lines aren't this one's


@dataclass(eq=False, slots=True)
class _Run:
    """A command being typed and waited for (``run``)."""

    done: asyncio.Future[int | None]
    capture: Capture
    started: bool = False  # its OSC 133 C came


class _Handler(TerminalHandler):
    def __init__(self, terminal: LiveTerminalImpl) -> None:
        self.terminal = terminal

    async def on_resize(self, cols: int, rows: int) -> None:
        await self.terminal.resize(cols, rows)


def _agent() -> str | None:
    """The Owner Label of the Agent Session acting now, even one that has ended, else None."""
    who = actor()
    session = session_of(who) if who is not None else None
    return session.label if session is not None else None


class LiveTerminalImpl:
    """Implements ``LiveTerminal``."""

    def __init__(self, core: Core, buffer: BufferImpl, launch: Launch, *, size: tuple[int, int],
                 root: Location | None, session: SessionId | None, agent: str | None,
                 harness: LiveSession | None) -> None:
        self.core = core
        self.buffer = buffer
        self.start = launch.cwd
        self.root = root
        self.session = session
        self.started_by = agent
        driver = harness.label if harness is not None else agent
        self.agents: frozenset[str] = frozenset({driver}) if driver is not None else frozenset()
        self.size = size
        embed = core.embeds.create(core.owner, Terminal(f"terminal {buffer.name}"), _Handler(self))
        assert isinstance(embed, TerminalEmbedImpl)
        self.embed = embed
        self.harness = harness
        """The Agent Session whose harness runs here; they end together."""
        self.integrated = launch.integrated
        self.state = TerminalState.STARTING
        self.exit_code: int | None = None
        self.used = False
        self.title = ""
        self.cwd: str | None = None
        self.cwd_host = ""
        # This machine's name, else the first one a program on the Host reported.
        self._own_name: str | None = socket.gethostname().lower() if launch.cwd.host == LOCAL else None
        self.home: PurePosixPath | None = None
        self.snapshot: Snapshot | None = None
        self.closed = False
        self._unwanted = False  # killed before its program started
        self._engine: TerminalEngine | None = None
        self._pty: PtyProcess | None = None
        self._screen: TermScreen | None = None
        self._base: int | None = None  # the Mark.line of the snapshot's line 0
        self._records: deque[_Record] = deque(maxlen=MAX_HISTORY)
        self._current: _Record | None = None
        self._next_id = 1
        self._at_prompt: str | None = None  # the last prompt Mark (A, B) since a command started
        self._prompt_at = 0.0  # when it came
        self._prompt = asyncio.Event()
        self._run: _Run | None = None
        self._input: deque[bytes] = deque()
        self._input_bytes = 0
        self._input_ready = asyncio.Event()
        self._flush: asyncio.TimerHandle | None = None
        self._redraw = False
        self._frames = 0

    @property
    def reader(self) -> TerminalEngine | None:
        return self._engine

    @property
    def host_names(self) -> frozenset[str]:
        return frozenset({self._own_name}) if self._own_name else frozenset()

    @property
    def elsewhere(self) -> bool:
        return self.cwd_host not in ("", "localhost", self._own_name)

    @property
    def alive(self) -> bool:
        return self.state is TerminalState.RUNNING

    # --- starting ---------------------------------------------------------------------------------

    async def launch(self, launch: Launch) -> None:
        """Start ``launch``, in a task of the core's own: the caller's context isn't kept with
        the program, and cancelling the caller doesn't cancel the start."""
        self.state, self._unwanted = TerminalState.STARTING, False
        await asyncio.shield(self.core.spawn_detached(self._launch(launch), name=f"terminal {self.buffer.name} start"))

    async def _launch(self, launch: Launch) -> None:
        try:
            await self._spawn(launch)
        except BaseException:
            self.state = TerminalState.ENDED
            if self._engine is None:  # never ran anything: nothing to keep
                self.core.buffers.close(self.buffer)
            raise

    async def _spawn(self, launch: Launch) -> None:
        with self.core.tracer.span("terminal.start", owner="core") as span:
            host = await self.core.hosts.get(launch.cwd.host)
            cols, rows = self.size
            engine = FACTORY(cols, rows, launch.scrollback_lines)
            env = {"TERM": "xterm-256color", "COLORTERM": "truecolor", **launch.env, TERMINAL_ENV: str(self.buffer.id)}
            pty = await host.spawn_pty(launch.argv, size=PtySize(cols, rows), cwd=launch.cwd.path, env=env)
            span.set("integrated", int(launch.integrated))
        try:
            if self.closed or self._unwanted:
                raise ValueError(f"{self.buffer.name} was ended before its program started")
            await self._begin(launch, pty, engine, host.home, (cols, rows))
        except BaseException:
            self.core.terminals.ending(pty)
            raise

    async def _begin(self, launch: Launch, pty: PtyProcess, engine: TerminalEngine, home: PurePosixPath,
                     started_at: tuple[int, int]) -> None:
        self.start, self.integrated, self.home = launch.cwd, launch.integrated, home
        if self.harness is not None and self.harness.starting is not None and not self.harness.starting.done():
            self.harness.starting.set_result(pty.pid)
        self._engine, self._pty, self._screen = engine, pty, None
        self.state, self.exit_code, self.title = TerminalState.RUNNING, None, ""
        self.used = False
        self.cwd, self.cwd_host = str(launch.cwd.path), ""
        self._current, self._at_prompt = None, None
        self._base = self.snapshot = None
        for record in self._records:
            record.gone = True
        self._prompt.clear()
        self._drop_input()
        self._input_ready.set()  # an earlier program's writer sees it has been replaced and ends
        self._input_ready = asyncio.Event()
        self._move(launch.cwd)
        if self.size != started_at:  # resized while it started
            size, self.size = self.size, started_at
            await self.resize(*size)
        self._show()
        self.core.spawn_detached(self._pump(pty, engine), name=f"terminal {self.buffer.name} output")
        self.core.spawn_detached(self._writer(pty), name=f"terminal {self.buffer.name} input")

    async def restart(self, launch: Launch) -> None:
        if self.closed or self.state is not TerminalState.ENDED:
            raise ValueError(f"{self.buffer.name}: its program is still running")
        if self.harness is not None:
            raise ValueError(f"{self.buffer.name}: its Agent Session has ended; start a new one")
        if launch.cwd.host != self.start.host:
            raise ValueError(f"{self.buffer.name} is on {self.start.host}")
        self._driven()
        await self.launch(launch)

    # --- output -----------------------------------------------------------------------------------

    async def _pump(self, pty: PtyProcess, engine: TerminalEngine) -> None:
        received = events = 0
        status: int | None = None
        lost = False
        with self.core.tracer.span("terminal.session", owner="core") as span:
            try:
                while data := await pty.read(READ_BYTES):
                    received += len(data)
                    if self._run is not None:
                        self._run.capture.feed(data)
                    found = engine.feed(data)
                    events += len(found)
                    for event in found:
                        self._event(event)
                    self._dirty()
                    await asyncio.sleep(0)  # a read with output waiting doesn't yield, and a flood never ends
                status = await pty.wait()
            except HostUnavailable:
                lost = True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - without its reader the program would hang unseen: end it
                log.exception("reading %s failed", self.buffer.name)
                with contextlib.suppress(HostUnavailable):
                    await pty.kill()
            finally:
                span.set("bytes", received)
                span.set("events", events)
                span.set("frames", self._frames)
                span.set("exit_status", status if status is not None else -1000)
        if pty is self._pty and not self.closed:
            self._ended(status, lost)

    def _event(self, event: EngineEvent) -> None:
        if isinstance(event, Reply):
            if _sendable(event):
                self._queue(event.data)
        elif isinstance(event, Mark):
            self._mark(event)
        elif isinstance(event, Title):
            self.title = display(event.text)
            self._redraw = True
        elif isinstance(event, Cwd):
            self._reported(event)
        elif isinstance(event, ClipboardWrite):
            if len(event.text.encode("utf-8", "replace")) <= MAX_CLIPBOARD_BYTES:
                self._clipboard(event.text)
        elif isinstance(event, ClipboardRead):
            self._clipboard(None)

    def _reported(self, event: Cwd) -> None:
        if not event.path.startswith("/") or "\0" in event.path or len(event.path) > MAX_CWD:
            return
        self.cwd, self.cwd_host = event.path, event.host.lower()
        if self._own_name is None and self.cwd_host not in ("", "localhost"):
            self._own_name = self.cwd_host
        self._redraw = True
        if not self.elsewhere:
            with contextlib.suppress(ValueError):  # not a normalized path: shown, but not followed
                self._move(Location(self.start.host, PurePosixPath(event.path)))

    def _move(self, directory: Location) -> None:
        """Follow the program's directory with the Buffer's, for its search
        roots and ``BufferMoved``; never for ``start``."""
        if not self.closed:
            with run_as(self.core.owner):
                self.core.buffers.set_directory(self.buffer, directory)

    def _clipboard(self, text: str | None) -> None:
        """Hand the program's wish to set the clipboard to ``text``, or to read it (None), to whoever decides."""
        found = self.core.services.provider(TerminalClipboard, self.buffer.scope_path)
        if found is None:
            return
        service, owner = found

        async def ask() -> None:
            if text is not None:
                await service.write(self, text)
            elif (answer := await service.read(self)) is not None:
                self._queue(_clipboard_reply(answer))

        with run_as(None):
            self.core.spawn(ask(), owner=owner, name=f"terminal {self.buffer.name} clipboard")

    def _mark(self, mark: Mark) -> None:
        if mark.kind in ("A", "B"):
            self._at_prompt, self._prompt_at = mark.kind, time.monotonic()
            self._prompt.set()
        elif mark.kind == "C":
            self._at_prompt = None
            self._prompt.clear()
            command = display(mark.command or "", MAX_COMMAND, keep="\n\t")
            self._current = _Record(self._next_id, self.cwd, command, int(time.time() * 1000), time.monotonic(),
                                    mark.line)
            self._next_id += 1
            self._records.append(self._current)
            if self._run is not None:
                self._run.started = True
        elif mark.kind == "D":
            record = self._current
            if record is not None:
                record.last = max(mark.line, record.first)
                record.exit_code = mark.exit_code
                record.duration_ms = int((time.monotonic() - record.t0) * 1000)
                self._current = None
            if self._run is not None and self._run.started and not self._run.done.done():
                self._run.done.set_result(mark.exit_code)

    def _dirty(self) -> None:
        if self._flush is None and not self.closed:
            self._flush = asyncio.get_running_loop().call_later(FRAME_SECONDS, self._show)

    def _show(self) -> None:
        if self._flush is not None:
            self._flush.cancel()
            self._flush = None
        engine = self._engine
        if engine is None or self.closed:
            return
        if engine.damaged or self._screen is None or self._redraw:
            self._screen = engine.screen(self._screen)
            self.embed.show(self._screen)
            self._frames += 1
            self._redraw = False

    def screen(self) -> TermScreen | None:
        self._show()
        return self._screen

    def scroll_range(self, height: int) -> tuple[int, int]:
        """The first and last ``Mark.line`` a text area ``height`` rows high
        can start at: the oldest line kept, and where it ends on the last
        row that isn't blank."""
        engine = self._engine
        if engine is None:
            return 0, 0
        first = engine.first_line
        return first, max(engine.screen_line + self._used_rows() - max(height, 1), first)

    def lines_from(self, line: int | None, height: int) -> Sequence[TermLine]:
        """``height`` rows from the ``Mark.line`` ``line``, or the last ones
        that aren't blank with None. Neither draws the screen nor touches
        the Buffer's text."""
        first, last = self.scroll_range(height)
        line = last if line is None else min(max(line, first), last)
        engine = self._engine
        if engine is None or self._screen is None:
            return ()
        at = line - engine.screen_line
        if at >= 0:
            return self.embed.lines[at : at + height]
        above = engine.scrollback(line, min(line + height, engine.screen_line))
        return (*(term_line(row, self._screen.cols) for row in above), *self.embed.lines[: height - len(above)])

    def _used_rows(self) -> int:
        rows = self.embed.lines
        n = len(rows)
        while n and rows[n - 1].blank:
            n -= 1
        return n

    def _ended(self, status: int | None, lost: bool) -> None:
        self.state, self.exit_code = TerminalState.ENDED, status
        self._drop_input()
        if lost:
            line = f"[the connection to {self.start.host} was lost]"
        elif status is None:
            line = "[the program ended]"
        elif status < 0:
            line = f"[the program was killed by signal {-status}]"
        else:
            line = f"[the program exited with status {status}]"
        if self._engine is not None:
            self._engine.feed(b"\x1b[0m\r\n" + line.encode() + b"\r\n")
        self._redraw = True
        self._show()
        self._stop_run("the shell exited")
        self._prompt.set()
        self.core.publish(TerminalEnded(scope=self.buffer.scope_path, buffer=self.buffer.id, exit_code=status),
                          source=self.core.owner.name)
        if self.harness is not None:
            self.harness.end(DetachReason.HARNESS_EXITED)

    def _stop_run(self, why: str) -> None:
        if self._run is not None and not self._run.done.done():
            self._run.done.set_exception(ValueError(why))

    # --- input --------------------------------------------------------------------------------------

    def send(self, data: bytes) -> None:
        if not data or not self.alive:
            return
        self._driven()
        if self._input_bytes + len(data) > MAX_INPUT_BYTES:
            raise ValueError(f"{self.buffer.name}: the program isn't reading its input")
        self.used = True
        self._queue(data)

    def _driven(self) -> None:
        """Remember the Agent Session acting now, if any, among ``agents``."""
        if (agent := _agent()) is not None:
            self.agents |= {agent}

    def _queue(self, data: bytes) -> None:
        """Input the user or, for a reply, nobody sent; dropped past the limit."""
        if not self.alive or self._input_bytes + len(data) > MAX_INPUT_BYTES:
            return
        self._input.append(data)
        self._input_bytes += len(data)
        self._input_ready.set()

    def _drop_input(self) -> None:
        self._input.clear()
        self._input_bytes = 0

    async def _writer(self, pty: PtyProcess) -> None:
        ready = self._input_ready
        while self._pty is pty and not self.closed:
            await ready.wait()
            ready.clear()
            while self._input and self._pty is pty:
                data = b"".join(self._input)
                self._drop_input()
                try:
                    await pty.write(data)
                except HostUnavailable:
                    return

    async def drained(self, timeout: float = 1.0) -> None:
        end = time.monotonic() + timeout
        while self._input and time.monotonic() < end:
            await asyncio.sleep(0.005)

    async def resize(self, cols: int, rows: int) -> None:
        if (cols, rows) == self.size and self._engine is not None:
            return
        self.size = (cols, rows)
        if self._engine is None:
            return
        self._engine.resize(cols, rows)
        self._redraw = True
        self._show()
        if self._pty is not None and self.state is not TerminalState.ENDED:
            with contextlib.suppress(HostUnavailable):
                await self._pty.resize(PtySize(cols, rows))

    async def foreground(self) -> Foreground:
        if not self.alive or self._pty is None:
            return Foreground(busy=False)
        try:
            return await self._pty.foreground()
        except HostUnavailable:
            return Foreground(busy=None)

    async def close_reason(self, _buffer: Buffer) -> str | None:
        if self.harness is not None and self.state is not TerminalState.ENDED:
            return f"{self.harness.name} is running"
        now = await self.foreground()
        if now.busy and now.command:
            return f"{display(now.command, 64)} is running"
        return None if now.busy is False else "a job may be running"

    # --- the Buffer's text ----------------------------------------------------------------------------

    def take_snapshot(self) -> Snapshot | None:
        engine, screen = self._engine, self.screen()
        if engine is None or screen is None:
            return None
        text = engine.text(scrollback=True)
        self._base = engine.first_line
        lines = text.split("\n")
        rows = len(screen.rows)
        top = max(0, len(lines) - rows)
        self.snapshot = Snapshot(top, screen, tuple(lines[top:]), tuple(engine.wrapped(r) for r in range(rows)))
        old = self.buffer.text
        last = old.line_count - 1
        with run_as(self.core.owner):
            self.buffer.apply([TextEdit(Range(Position(0, 0), Position(last, len(old.line(last)))), text)])
        return self.snapshot

    @property
    def records(self) -> Sequence[CommandRecord]:
        return tuple(self._public(r) for r in self._records)

    def _public(self, r: _Record) -> CommandRecord:
        output: tuple[int, int] | None = None
        if not r.gone and r.last is not None and self._engine is not None and (
                r.first == r.last or self._engine.scrollback(r.first, r.first + 1)):
            output = (r.first, r.last)
        return CommandRecord(r.id, self.buffer.name, str(self.start.host), r.cwd, r.command, r.started_ms,
                             r.duration_ms, r.exit_code, output)

    def output_range(self, command: int) -> Range | None:
        r = next((r for r in self._records if r.id == command), None)
        if r is None:
            raise KeyError(command)
        base = self._base
        if base is None or r.gone:
            return None
        text = self.buffer.text
        first = r.first - base
        last = (r.last if r.last is not None else base + text.line_count) - base
        if last <= first:  # no output: the command's own line
            first, last = first - 1, first
        if first < 0 or last > text.line_count:
            return None
        return Range(Position(first, 0), Position(last - 1, len(text.line(last - 1))))

    # --- running a command ----------------------------------------------------------------------------

    async def run(self, command: str, *, timeout: float, prompt_timeout: float, output_max: int) -> RunResult:
        name = self.buffer.name
        if not self.alive:
            raise ValueError(f"{name}: the shell has exited")
        if not self.integrated:
            raise ValueError(f"{name} has no shell integration")
        if self._current is not None or self._run is not None:
            raise ValueError(f"{name}: a command is running")
        loop = asyncio.get_running_loop()
        run = self._run = _Run(loop.create_future(), Capture(output_max))
        self._driven()
        try:
            await self._wait_prompt(loop.time() + prompt_timeout)
            # The prompt marks are output any program can forge, so without this a command could
            # be typed into whatever program is running (ssh, a REPL).
            if (await self.foreground()).busy is not False:
                raise ValueError(f"{name}: a job is running")
            if self._engine is None or run.done.done():
                raise ValueError(f"{name}: the shell has exited")
            self._at_prompt, run.started, run.capture = None, False, Capture(output_max)
            started, before = time.monotonic(), self._next_id
            self.send(self._engine.encode_paste(command) + b"\r")
            timed_out, code = False, None
            try:
                code = await asyncio.wait_for(asyncio.shield(run.done), max(0.0, timeout))
            except TimeoutError:
                timed_out = True
            output, cut = run.capture.text()
            record = next((r for r in self._records if r.id >= before), None)
            return RunResult(code, timed_out, output, cut, int((time.monotonic() - started) * 1000),
                             record.cwd if record is not None else self.cwd)
        finally:
            run.done.cancel()
            if run.done.done() and not run.done.cancelled():
                run.done.exception()  # retrieved, so no warning when nobody waited for it
            self._run = None

    async def _wait_prompt(self, deadline: float) -> None:
        """Wait until the shell reads a command line: its prompt is drawn
        (Mark B), or it started one (Mark A) and no B followed within
        ``PROMPT_SETTLE`` seconds, for a prompt that doesn't send B."""
        loop = asyncio.get_running_loop()
        while True:
            if not self.alive:
                raise ValueError("the shell has exited")
            if self._at_prompt == "B" or (
                    self._at_prompt == "A" and time.monotonic() - self._prompt_at >= PROMPT_SETTLE):
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ValueError("the shell didn't show a prompt in time")
            self._prompt.clear()
            wait = min(remaining, PROMPT_SETTLE) if self._at_prompt == "A" else remaining
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._prompt.wait(), wait)

    # --- ending -------------------------------------------------------------------------------------

    async def kill(self) -> None:
        if self.state is TerminalState.STARTING:
            self._unwanted = True
        elif self._pty is not None and self.alive:
            await self._pty.kill()

    def close(self) -> None:
        """The Buffer closed: end the program and drop the Embed."""
        if self.closed:
            return
        self.closed = True
        if self._flush is not None:
            self._flush.cancel()
            self._flush = None
        if self._pty is not None and self.alive:
            self.core.terminals.ending(self._pty)
        self.state = TerminalState.ENDED
        self._input_ready.set()
        self._prompt.set()
        self._stop_run("the terminal was closed")
        self.embed.close()
        if self.harness is not None:
            self.harness.end(DetachReason.HARNESS_EXITED)


class LiveTerminalsImpl:
    """Implements ``LiveTerminals``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._terminals: dict[str, LiveTerminalImpl] = {}  # by Buffer id
        self._kills: set[asyncio.Task[None]] = set()

    def all(self) -> Sequence[LiveTerminalImpl]:
        return list(self._terminals.values())

    def running(self) -> tuple[str, ...]:
        """The names of those whose program hasn't ended."""
        return tuple(t.buffer.name for t in self.all() if t.state is not TerminalState.ENDED)

    def get(self, buffer: Buffer) -> LiveTerminalImpl | None:
        return self._terminals.get(buffer.id)

    async def start(self, launch: Launch, *, name: str, type: BufferType = TERMINAL,
                    size: tuple[int, int] | None = None, root: Location | None = None,
                    session: SessionId | None = None) -> LiveTerminalImpl:
        if not launch.argv:
            raise ValueError("a terminal needs a program to run")
        if not type.is_a(TERMINAL):
            raise ValueError(f"{type} isn't a kind of terminal")
        if session is not None and all(s.id != session for s in self.core.agents.sessions):
            raise ValueError("the Agent Session has ended")
        t = self.create(launch, name=name, type=type, size=size, root=root, session=session, agent=_agent())
        await t.launch(launch)
        return t

    def create(self, launch: Launch, *, name: str, type: BufferType, size: tuple[int, int] | None,
               session: SessionId | None, agent: str | None, root: Location | None = None,
               harness: LiveSession | None = None) -> LiveTerminalImpl:
        """The terminal and its Buffer, before ``launch`` runs in it."""
        b = self.core.buffers.create_for(self.core.owner, name, type=type, read_only=True, directory=launch.cwd)
        with run_as(self.core.owner):
            t = LiveTerminalImpl(self.core, b, launch, size=size or DEFAULT_SIZE, root=root, session=session,
                                 agent=agent, harness=harness)
            self._terminals[b.id] = t
            self.core.buffers.guard_close(b, t.close_reason)
            self.core.scopes.own(None, b.scope, lambda: self._closed(t))
        return t

    def _closed(self, t: LiveTerminalImpl) -> None:
        self._terminals.pop(t.buffer.id, None)
        t.close()

    def ending(self, pty: PtyProcess) -> None:
        """Kill ``pty``; ``close`` waits for it."""

        async def kill() -> None:
            with contextlib.suppress(HostUnavailable):
                await pty.kill()

        task = asyncio.get_running_loop().create_task(kill(), name="terminal kill")
        self._kills.add(task)
        task.add_done_callback(self._kills.discard)

    def session_ended(self, session: SessionId) -> None:
        for t in self.all():
            if t.session == session:
                t.session = None
                self.core.spawn_detached(t.kill(), name=f"terminal {t.buffer.name} kill")

    def sync(self, view: ViewImpl) -> None:
        """``view`` came to show another Buffer or changed its types: draw the live screen unless it browses."""
        t = self.get(view.buffer)
        if t is None or t.closed or view.is_prompt:
            return
        mode = view.active(INPUT)
        view.set_embed_unchecked(t.embed if mode is None or mode == LIVE_INPUT else None)

    def keeps(self, view: ViewImpl) -> bool:
        """Whether ``view`` stays when whoever opened it, not an Agent Session, goes away."""
        return self.get(view.buffer) is not None and not (view.opener is not None and view.opener.agent_session)

    async def close(self) -> None:
        """The core is closing: end every program."""
        for t in self.all():
            self.core.buffers.close(t.buffer)
        if self._kills:
            await asyncio.wait(self._kills)
