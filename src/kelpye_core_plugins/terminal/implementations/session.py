"""One terminal: its pseudo-terminal on a Host, the engine over its output,
and the Embed every View showing it draws.

Output: one task reads the ``PtyProcess``, feeds the engine and acts on what
the program asked for (``policy.py``); screens are shown at most once per
``FRAME_SECONDS``, the newest winning. Input: keys, pastes and replies queue
(at most ``MAX_INPUT_BYTES``) for one writer task, so a program that stops
reading can't block the editor. Every queue and record list is bounded.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import shlex
import shutil
import socket
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.host import HostUnavailable, PtyProcess, PtySize
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.terminal.interfaces import (
    CLIPBOARD_READ,
    CLIPBOARD_WRITE,
    EDITOR,
    ENV,
    MAX_HISTORY,
    SCROLLBACK_LINES,
    SETTINGS,
    SHELL,
    SHELL_INTEGRATION,
    CommandRecord,
)
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.embed import Terminal, TerminalEmbed, TerminalHandler, TermRow, TermScreen
from kelpye.interfaces.ui.prompt import USER as ONLY_USER
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.visit import TERMINAL_ENV
from kelpye_core_plugins.terminal.implementations import policy, shell
from kelpye_core_plugins.terminal.implementations.capture import Capture
from kelpye_core_plugins.terminal.interfaces.engine import (
    ClipboardRead,
    ClipboardWrite,
    Cwd,
    EngineEvent,
    Mark,
    Reply,
    TerminalEngine,
    Title,
)
from kelpye_core_plugins.terminal.interfaces.links import MAX_LINK_TOKEN, LinkBase, Osc8

if TYPE_CHECKING:
    from kelpye_core_plugins.terminal.implementations.terminals import Terminals

log = logging.getLogger(__name__)

FRAME_SECONDS = 0.016
READ_BYTES = 65536
MAX_INPUT_BYTES = 4 * 1024 * 1024  # input queued for a program that isn't reading
MAX_CWD = 4096
MAX_COMMAND = 8192  # characters of a command line kept in a CommandRecord
DEFAULT_SIZE = (120, 40)
QUIET_SECONDS = 10.0  # after a refused clipboard ask, the terminal's next asks are refused unasked
PROMPT_SETTLE = 0.3  # seconds a prompt start (OSC 133 A) waits for its end (B)  # until a View reports its size


AGENT: contextvars.ContextVar[str | None] = contextvars.ContextVar("terminal_agent", default=None)
"""The label of the Agent Session a terminal Command runs for, if any
(set by the Commands' middleware): input it sends marks the terminal as
driven by that agent."""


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


class _Handler(TerminalHandler):
    def __init__(self, session: Session) -> None:
        self.session = session

    async def on_resize(self, cols: int, rows: int) -> None:
        await self.session.resize(cols, rows)


class Session:
    def __init__(self, terms: Terminals, buffer: Buffer, host: HostId, agent: str | None,
                 size: tuple[int, int], *, default_for: Location | None = None) -> None:
        self.terms = terms
        self.default_for = default_for  # the root this is the default terminal of, wherever its shell goes
        self.api = terms.api
        self.buffer = buffer
        self.host_id = host
        self.who = agent or "you"
        # Agent Sessions (labels) that started this terminal or sent it input, ever. Anything they ran
        # may still be running, so clipboard reads here never exceed what agents may read themselves.
        self.agents: set[str] = {agent} if agent else set()
        self.size = size
        self.embed: TerminalEmbed = self.api.embed(Terminal(f"terminal {buffer.name}"), _Handler(self))
        self.state = "starting"  # starting, running, ended
        self.engine: TerminalEngine | None = None
        self.screen: TermScreen | None = None
        self.pty: PtyProcess | None = None
        self.shell_kind: str | None = None
        self.integrated = False
        self.exit_code: int | None = None
        self.cwd: str | None = None
        self.cwd_host = ""  # the host of the last directory reported (OSC 7), lower-case
        # The name the Host goes by in OSC 7 and file:// URLs: this machine's, else the first one reported.
        self.own_host: str | None = socket.gethostname().lower() if host == LOCAL else None
        self.home: PurePosixPath | None = None
        self.values: dict[str, Any] = {}  # SETTINGS, resolved where the shell last started
        self.title = ""
        self.records: deque[_Record] = deque(maxlen=MAX_HISTORY)
        self.current: _Record | None = None
        self.at_prompt: str | None = None  # the last prompt Mark (A, B) since a command started
        self._prompt_at = 0.0  # when it came
        self.snapshot_first = 0  # the Buffer line of the screen's top row, as of the last copy mode
        self.snapshot_screen: tuple[str, ...] = ()
        self.snapshot_rows: tuple[TermRow, ...] = ()  # as drawn, for which cells were links
        self.snapshot_wrapped: tuple[bool, ...] = ()
        self.snapshot_cols = 0
        self.snapshot_base: int | None = None  # the Mark.line of the Buffer's line 0, once copy mode has started
        self.closed = False
        self.frames = 0
        self._next_id = 1
        self._prompt = asyncio.Event()
        self._done: asyncio.Future[int | None] | None = None
        self._done_started = False
        self.capture: Capture | None = None
        self._input: deque[bytes] = deque()
        self._input_bytes = 0
        self._input_ready = asyncio.Event()
        self._flush: asyncio.TimerHandle | None = None
        self._redraw = False
        self._asking = False
        self._quiet_until = 0.0
        self._tasks: set[asyncio.Task[Any]] = set()

    # --- settings and display ---------------------------------------------------------------------

    def _editor(self) -> dict[str, str]:
        """``EDITOR`` and ``VISUAL`` from ``terminal.editor``, if its program is on this core's ``PATH``."""
        editor = self.setting(EDITOR)
        try:
            program = shlex.split(editor)[:1]
        except ValueError:
            return {}
        if not program or shutil.which(program[0]) is None:
            return {}
        return {"EDITOR": editor, "VISUAL": editor}

    def setting[T](self, setting: Setting[T]) -> T:
        """A terminal Setting as resolved when the shell started, at the
        directory it started in: a directory the program reports later
        (OSC 7, untrusted) never changes it."""
        return self.values[setting.name]  # type: ignore[no-any-return]

    @property
    def alive(self) -> bool:
        return self.state == "running"

    def shown_cwd(self) -> str:
        cwd = self.cwd or "?"
        home = str(self.home) if self.home is not None else None
        if home and home != "/" and (cwd == home or cwd.startswith(home + "/")):
            cwd = "~" + cwd[len(home):]
        return policy.display(cwd, 1024)

    def view_title(self) -> str:
        """``<host>:<cwd> · <who> — <program title>``. The program sets only
        the last part, so a long title can't push kelpye's out of view."""
        ours = f"{self.host_id}:{self.shown_cwd()} · {self.who}"
        return f"{ours} — {self.title}" if self.title else ours

    def views(self) -> Iterator[View]:
        seen: set[str] = set()
        for client in self.api.clients():
            for v in (*client.layout.views(), *client.layout.floats()):
                if v.buffer.id == self.buffer.id and v.id not in seen:
                    seen.add(v.id)
                    yield v

    # --- starting ---------------------------------------------------------------------------------

    async def start(self, cwd: PurePosixPath | None) -> None:
        """Start the shell in ``cwd`` (None: the last directory it reported, else home)."""
        api = self.api
        with api.span("terminal.start") as span:
            host = await api.host(self.host_id)
            self.home = host.home
            if cwd is None:
                cwd = PurePosixPath(self.cwd) if self.cwd else host.home
            start = Location(self.host_id, cwd)
            self.values = {s.name: api.settings.get(s, start) for s in SETTINGS if s.read_at == "directory"}
            self._move(start)
            configured = self.setting(SHELL)
            kind = shell.shell_kind(configured) if configured else None
            login = await self.terms.login(host) if not configured or kind == "zsh" else None
            if not configured and login is not None:
                kind = shell.shell_kind((login.path,))
            directory = None
            if self.setting(SHELL_INTEGRATION) and kind is not None:
                directory = await self.terms.integration(host)
            env = {"TERM": "xterm-256color", "COLORTERM": "truecolor", TERMINAL_ENV: str(self.buffer.id),
                   **(self._editor() if self.host_id == LOCAL else {}), **self.setting(ENV)}
            launch = shell.launch(configured, login, env, directory)
            cols, rows = self.size
            engine = self.terms.factory(cols, rows, self.setting(SCROLLBACK_LINES))
            pty = await host.spawn_pty(launch.argv, size=PtySize(cols, rows), cwd=cwd, env=launch.env)
            span.set("integrated", int(launch.integrated))
        if self.closed:
            await pty.kill()
            return
        self.engine, self.pty, self.screen = engine, pty, None
        self.shell_kind, self.integrated = kind, launch.integrated
        self.state, self.exit_code, self.title, self.cwd, self.cwd_host = "running", None, "", str(cwd), ""
        self.current, self.at_prompt = None, None
        self._prompt.clear()
        self._input.clear()
        self._input_bytes = 0
        self._input_ready.set()  # an earlier shell's writer sees it has been replaced and ends
        self._input_ready = asyncio.Event()
        self._show()
        api.spawn_task(self._pump(pty, engine), name=f"terminal {self.buffer.name} output")
        api.spawn_task(self._writer(pty), name=f"terminal {self.buffer.name} input")
        for v in list(self.views()):
            self.terms.sync(v)

    # --- output -----------------------------------------------------------------------------------

    async def _pump(self, pty: PtyProcess, engine: TerminalEngine) -> None:
        received = events = 0
        status: int | None = None
        lost = False
        with self.api.span("terminal.session") as span:
            try:
                while True:
                    try:
                        data = await pty.read(READ_BYTES)
                    except HostUnavailable:
                        lost = True
                        break
                    if not data:
                        break
                    received += len(data)
                    if self.capture is not None:
                        self.capture.feed(data)
                    found = engine.feed(data)
                    events += len(found)
                    for event in found:
                        self._event(event)
                    self._dirty()
                if not lost:
                    try:
                        status = await pty.wait()
                    except HostUnavailable:
                        lost = True
            except asyncio.CancelledError:
                self._kill_soon(pty)  # the Plugin is going away
                raise
            finally:
                span.set("bytes", received)
                span.set("events", events)
                span.set("frames", self.frames)
                span.set("exit_status", status if status is not None else -1000)
        if pty is self.pty and not self.closed:
            self._ended(status, lost)

    def _event(self, event: EngineEvent) -> None:
        if isinstance(event, Reply):
            if policy.sendable(event):
                self.send(event.data, force=True)
        elif isinstance(event, Mark):
            self._mark(event)
        elif isinstance(event, Title):
            self.title = policy.display(event.text)
            self._redraw = True
        elif isinstance(event, Cwd):
            if event.path.startswith("/") and "\0" not in event.path and len(event.path) <= MAX_CWD:
                self.cwd, self.cwd_host = event.path, event.host.lower()
                if self.own_host is None and self.cwd_host not in ("", "localhost"):
                    self.own_host = self.cwd_host
                self._redraw = True
                if not self.cwd_elsewhere:
                    try:
                        self._move(Location(self.host_id, PurePosixPath(event.path)))
                    except ValueError:  # not a normalized path: shown, but not followed
                        pass
        elif isinstance(event, ClipboardWrite):
            self._clipboard_write(event.text)
        elif isinstance(event, ClipboardRead):
            self._clipboard_read()

    def _mark(self, mark: Mark) -> None:
        if mark.kind in ("A", "B"):
            self.at_prompt, self._prompt_at = mark.kind, time.monotonic()
            self._prompt.set()
        elif mark.kind == "C":
            self.at_prompt = None
            self._prompt.clear()
            command = policy.display(mark.command or "", MAX_COMMAND, keep="\n\t")
            self.current = _Record(self._next_id, self.cwd, command, int(time.time() * 1000), time.monotonic(),
                                   mark.line)
            self._next_id += 1
            self.records.append(self.current)
            if self._done is not None:
                self._done_started = True
        elif mark.kind == "D":
            record = self.current
            if record is not None:
                record.last = max(mark.line, record.first)
                record.exit_code = mark.exit_code
                record.duration_ms = int((time.monotonic() - record.t0) * 1000)
                self.current = None
            if self._done is not None and self._done_started and not self._done.done():
                self._done.set_result(mark.exit_code)

    def _dirty(self) -> None:
        if self._flush is None and not self.closed:
            self._flush = asyncio.get_running_loop().call_later(FRAME_SECONDS, self._show)

    def _show(self) -> None:
        self._flush = None
        engine = self.engine
        if engine is None or self.closed:
            return
        if engine.damaged or self.screen is None or self._redraw:
            self.screen = engine.screen(self.screen)
            self.embed.show(self.screen)
            self.frames += 1
            self._redraw = False

    def refresh(self) -> TermScreen | None:
        """Show the screen now if it changed, and return it."""
        self._show()
        return self.screen

    def _ended(self, status: int | None, lost: bool) -> None:
        self.state, self.exit_code = "ended", status
        self._input.clear()
        self._input_bytes = 0
        if lost:
            line = f"[the connection to {self.host_id} was lost]"
        elif status is not None and status < 0:
            line = f"[the shell was killed by signal {-status}]"
        else:
            line = f"[the shell exited with status {status}]"
        if self.engine is not None:
            self.engine.feed(b"\x1b[0m\r\n" + line.encode() + b"\r\n")
        self._redraw = True
        self._show()
        if self._done is not None and not self._done.done():
            self._done.set_exception(ValueError("the shell exited"))
        self._prompt.set()
        for v in list(self.views()):
            if LIVE_INPUT in v.types:
                self.enter_copy(v)

    # --- what programs ask for ----------------------------------------------------------------------

    @property
    def cwd_elsewhere(self) -> bool:
        """Whether the last directory reported names another machine (a
        program over ssh, say): its paths aren't on this Host."""
        return self.cwd_host not in ("", "localhost", self.own_host)

    def link_base(self) -> LinkBase:
        home = self.home or PurePosixPath("/")
        return LinkBase(self.host_id, PurePosixPath(self.cwd) if self.cwd else home, home,
                        frozenset({self.own_host}) if self.own_host else frozenset())

    def _move(self, directory: Location) -> None:
        """Follow the shell's directory with the Buffer's ``directory``, for
        its title, search roots and ``BufferMoved``; never for
        the Settings above."""
        if not self.closed:
            self.api.buffers.set_directory(self.buffer, directory)

    def _host_name(self) -> str:
        return str(self.host_id)

    def _clipboard_write(self, text: str) -> None:
        if not policy.fits_clipboard(text):
            return
        rule = self.setting(CLIPBOARD_WRITE)
        client = self.api.active_client()
        if rule == "deny" or client is None:
            return
        if rule == "allow":
            client.set_clipboard(text)
            return
        label = (f"A program in {self.buffer.name} on {self._host_name()} wants to set the clipboard "
                 f"({len(text)} characters). Allow? ")
        self._ask(label, lambda: client.set_clipboard(text))

    def _clipboard_read(self) -> None:
        rule = self.setting(CLIPBOARD_READ)
        if self.agents:  # what an agent ran could hand the clipboard to it: no more than it may read itself
            rule = policy.stricter(rule, self.api.agent_permissions.decide(policy.AGENT_READ_CLIPBOARD).policy)
        client = self.api.active_client()
        if rule == "deny" or client is None:
            return

        async def answer() -> None:
            text = await client.read_clipboard()
            if text is not None and self.alive:
                self.send(policy.clipboard_reply(text), force=True)

        if rule == "allow":
            self.api.spawn_task(answer(), name="terminal clipboard read")
            return
        driven = f" (a terminal {', '.join(sorted(self.agents))} typed into)" if self.agents else ""
        label = (f"A program in {self.buffer.name}{driven} on {self._host_name()} asks to read the clipboard. "
                 "Allow? ")
        self._ask(label, answer)

    def _ask(self, label: str, then: Callable[[], Any]) -> None:
        """Ask the user (only their own typing answers) and run ``then`` on
        "allow". The program chooses when this appears, perhaps as the user
        presses RET or types "y" for it, so "no" is selected first and "allow"
        must be chosen. One question per terminal at a time; asks meanwhile
        are refused."""
        client = self.api.active_client()
        if self._asking or client is None or time.monotonic() < self._quiet_until:
            return
        self._asking = True

        async def ask() -> None:
            try:
                ok = await client.prompt.choose(
                    label, [Candidate("no", False), Candidate("allow", True)], answerer=ONLY_USER) is True
            except Exception:  # noqa: BLE001 - cancelled, or another prompt is open: refused
                ok = False
            finally:
                self._asking = False
            if not ok:
                self._quiet_until = time.monotonic() + QUIET_SECONDS  # a refused program can't ask again at once
            else:
                result = then()
                if asyncio.iscoroutine(result):
                    await result

        self.api.spawn_task(ask(), name="terminal ask")

    # --- input --------------------------------------------------------------------------------------

    def send(self, data: bytes, *, force: bool = False) -> None:
        """Queue input for the program; dropped once it has exited. Raises
        ValueError past ``MAX_INPUT_BYTES`` waiting (a reply is dropped instead)."""
        if not data or not self.alive:
            return
        if not force and (agent := AGENT.get()) is not None:
            self.agents.add(agent)
        if self._input_bytes + len(data) > MAX_INPUT_BYTES:
            if force:
                return
            raise ValueError(f"{self.buffer.name}: the program isn't reading its input")
        self._input.append(data)
        self._input_bytes += len(data)
        self._input_ready.set()

    async def _writer(self, pty: PtyProcess) -> None:
        ready = self._input_ready
        while self.pty is pty and not self.closed:
            await ready.wait()
            ready.clear()
            while self._input and self.pty is pty:
                data = b"".join(self._input)
                self._input.clear()
                self._input_bytes = 0
                try:
                    await pty.write(data)
                except HostUnavailable:
                    return

    async def drained(self, timeout: float = 1.0) -> None:
        """Wait (at most ``timeout``) until queued input has been written."""
        end = time.monotonic() + timeout
        while self._input and time.monotonic() < end:
            await asyncio.sleep(0.005)

    async def resize(self, cols: int, rows: int) -> None:
        if (cols, rows) == self.size and self.engine is not None:
            return
        self.size = (cols, rows)
        if self.engine is None:
            return
        self.engine.resize(cols, rows)
        self._redraw = True
        self._show()
        if self.alive and self.pty is not None:
            with contextlib.suppress(HostUnavailable):
                await self.pty.resize(PtySize(cols, rows))

    async def running(self) -> bool | None:
        """Whether a job holds the terminal (``Foreground.busy``); False once ended."""
        if not self.alive or self.pty is None:
            return False
        try:
            return (await self.pty.foreground()).busy
        except HostUnavailable:
            return None

    async def close_reason(self, _buffer: Buffer) -> str | None:
        if not self.alive or self.pty is None:
            return None
        try:
            fg = await self.pty.foreground()
        except HostUnavailable:
            return None
        if fg.busy is False:
            return None
        if fg.busy and fg.command:
            return f"{policy.display(fg.command, 64)} is running"
        return "a job may be running"

    # --- copy mode ----------------------------------------------------------------------------------

    def snapshot(self) -> None:
        """The Buffer's text becomes the scrollback and screen."""
        engine = self.engine
        screen = self.refresh()
        if engine is None or screen is None:
            return
        text = engine.text(scrollback=True)
        self.snapshot_base = engine.first_line
        lines = text.split("\n")
        rows = len(screen.rows)
        self.snapshot_first = max(0, len(lines) - rows)
        self.snapshot_screen = tuple(lines[self.snapshot_first:])
        self.snapshot_rows, self.snapshot_cols = screen.rows, screen.cols
        self.snapshot_wrapped = tuple(engine.wrapped(r) for r in range(rows))
        b = self.buffer
        old = b.text
        last = old.line_count - 1
        b.apply([TextEdit(Range(Position(0, 0), Position(last, len(old.line(last)))), text)])

    def enter_copy(self, view: View, at: tuple[int, int] | None = None) -> None:
        self.before_copy(view, at)
        view.enter(NORMAL)

    def before_copy(self, view: View, at: tuple[int, int] | None = None) -> None:
        """Ready ``view`` for copy mode, with the cursor at the live screen's (row, col)
        cell ``at``, the text staying where it was drawn; else at the program's cursor."""
        with self.api.as_owner():  # the Buffer is read-only to a caller of the Console Service
            self.snapshot()
        view.set_embed(None)
        if at is not None:
            view.scroll_to(self.snapshot_first, 0)
            view.select(SelectionSet.cursor(self.copy_position(at)))
            return
        line, col = self.snapshot_first, 0
        if self.screen is not None and self.screen.cursor is not None:
            row, cell = self.screen.cursor
            line = self.snapshot_first + row
            col = cell_index(self.snapshot_screen[row] if row < len(self.snapshot_screen) else "", cell)
        pos = view.buffer.text.clamp(Position(line, col))
        view.select(SelectionSet.cursor(pos))
        view.reveal(pos)

    def copy_position(self, at: tuple[int, int]) -> Position:
        """Where the live screen's (row, col) cell ``at`` is in the text of the last copy mode."""
        row = min(max(at[0], 0), max(len(self.snapshot_screen) - 1, 0))
        line = self.snapshot_screen[row] if self.snapshot_screen else ""
        return self.buffer.text.clamp(Position(self.snapshot_first + row, cell_index(line, max(at[1], 0))))

    def leave_copy(self, view: View) -> None:
        self.before_live(view)
        view.enter(LIVE_INPUT)

    def before_live(self, view: View) -> None:
        """Draw the live screen in ``view`` again."""
        if self.state == "ended":
            raise ValueError(f"{self.buffer.name}: the shell has exited; r starts a new one")
        view.set_embed(self.embed)

    def link_input(self, at: tuple[int, int] | Position) -> tuple[str, int, Osc8 | None]:
        """What ``resolve_link`` reads at ``at``: a (row, col) cell of the live
        screen, or a Buffer position of the last copy mode. Returns the line,
        soft-wrapped rows joined, the index in it, and the OSC 8 link there.
        Raises ValueError for an OSC 8 link in copy mode on a row that has
        changed since."""
        engine = self.engine
        if engine is None:
            raise ValueError(f"{self.buffer.name}: the shell hasn't started")
        if isinstance(at, Position):
            row, index = at.line - self.snapshot_first, at.col
            if not 0 <= row < len(self.snapshot_screen):  # scrollback: plain text, not joined
                text = self.buffer.text
                return (text.line(at.line) if 0 <= at.line < text.line_count else ""), index, None
            rows, pad, flags = self.snapshot_screen, self.snapshot_cols, self.snapshot_wrapped
            wrapped: Callable[[int], bool] = lambda r: r < len(flags) and flags[r]  # noqa: E731
            linked = row < len(self.snapshot_rows) and _linked(self.snapshot_rows[row], cell_col(rows[row], index))
        else:
            screen = self.refresh()
            row = at[0]
            if screen is None or not 0 <= row < len(screen.rows):
                return "", 0, None
            rows = tuple("".join(span.text for span in r) for r in screen.rows)
            wrapped, pad, linked = engine.wrapped, 0, True
            index = cell_index(rows[row], at[1])

        def text_of(r: int) -> str:  # a wrapped row in copy mode lost its trailing spaces
            line = rows[r]
            return line + " " * (pad - cell_width(line)) if pad and wrapped(r) else line

        first = last = row
        before = after = 0
        while first > 0 and wrapped(first - 1) and before <= MAX_LINK_TOKEN:
            first -= 1
            before += len(text_of(first))
        while last + 1 < len(rows) and wrapped(last) and after <= MAX_LINK_TOKEN:
            last += 1
            after += len(text_of(last))
        parts = [text_of(r) for r in range(first, last + 1)]
        line, index = "".join(parts), before + index
        if not linked or not 0 <= index < len(line):
            return line, index, None
        if isinstance(at, Position):
            now = engine.text(scrollback=False).split("\n")
            if row >= len(now) or now[row] != self.snapshot_screen[row]:
                raise ValueError("the screen has changed since copy mode started; enter copy mode again")
        cells = [(r, c) for r, part in zip(range(first, last + 1), parts, strict=True) for c in _cells(part)]
        target = engine.link_at(*cells[index])
        if not target:
            return line, index, None
        lo = hi = index
        while lo > 0 and engine.link_at(*cells[lo - 1]) == target:
            lo -= 1
        while hi + 1 < len(cells) and engine.link_at(*cells[hi + 1]) == target:
            hi += 1
        return line, index, Osc8(target, line[lo:hi + 1])

    # --- agent runs ---------------------------------------------------------------------------------

    async def wait_prompt(self, deadline: float) -> None:
        """Wait until the shell reads a command line: its prompt is drawn
        (Mark B), or it started one (Mark A) and no B followed within
        ``PROMPT_SETTLE`` seconds, for a prompt that doesn't send B."""
        loop = asyncio.get_running_loop()
        while True:
            if not self.alive:
                raise ValueError("the shell has exited")
            if self.at_prompt == "B" or (
                    self.at_prompt == "A" and time.monotonic() - self._prompt_at >= PROMPT_SETTLE):
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ValueError("the shell didn't show a prompt in time")
            self._prompt.clear()
            wait = min(remaining, PROMPT_SETTLE) if self.at_prompt == "A" else remaining
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._prompt.wait(), wait)

    async def type_and_wait(self, command: str, deadline: float, capture: Capture | None) -> int | None | str:
        """Type ``command`` at the prompt and wait for it to finish: its exit
        code, or ``"timeout"``."""
        assert self.engine is not None
        loop = asyncio.get_running_loop()
        done: asyncio.Future[int | None] = loop.create_future()
        self._done, self._done_started, self.capture = done, False, capture
        self.at_prompt = None
        try:
            self.send(self.engine.encode_paste(command) + b"\r")
            try:
                return await asyncio.wait_for(asyncio.shield(done), max(0.0, deadline - loop.time()))
            except TimeoutError:
                return "timeout"
        finally:
            self._done, self.capture = None, None

    def output_range(self, r: _Record) -> Range | None:
        """Where ``r``'s output is in the Buffer's text (``CommandSpan``)."""
        base = self.snapshot_base
        if base is None:
            return None
        text = self.buffer.text
        first = r.first - base
        last = (r.last if r.last is not None else base + text.line_count) - base
        if last <= first:  # no output: the command's own line
            first, last = first - 1, first
        if first < 0 or last > text.line_count:
            return None
        return Range(Position(first, 0), Position(last - 1, len(text.line(last - 1))))

    def record(self, r: _Record) -> CommandRecord:
        output: tuple[int, int] | None = None
        if r.last is not None and self.engine is not None and (r.first == r.last or self.engine.scrollback(r.first, r.first + 1)):
            output = (r.first, r.last)
        return CommandRecord(r.id, self.buffer.name, str(self.host_id), r.cwd, r.command, r.started_ms,
                             r.duration_ms, r.exit_code, output)

    # --- ending -------------------------------------------------------------------------------------

    def _kill_soon(self, pty: PtyProcess) -> None:
        task = asyncio.get_running_loop().create_task(pty.kill())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def kill(self) -> None:
        """End the shell's session; the Buffer stays."""
        if self.pty is not None and self.alive:
            self.api.spawn_task(self.pty.kill(), name="terminal kill")

    def close(self) -> None:
        """The Buffer closed: kill the shell and drop the Embed."""
        if self.closed:
            return
        self.closed = True
        if self._flush is not None:
            self._flush.cancel()
            self._flush = None
        if self.pty is not None and self.state != "ended":
            self._kill_soon(self.pty)
        self.state = "ended"
        self._input_ready.set()
        if self._done is not None and not self._done.done():
            self._done.set_exception(ValueError("the terminal was closed"))
        self.embed.close()


def cell_index(line: str, cell: int) -> int:
    """The code-point index in ``line`` of screen column ``cell``."""
    at = index = 0
    for cluster, width in graphemes(line):
        if at + width > cell:
            return index
        at += width
        index += len(cluster)
    return index


def cell_col(line: str, index: int) -> int:
    """The screen column of code-point ``index`` in ``line``."""
    at = i = 0
    for cluster, width in graphemes(line):
        if i >= index:
            break
        at += width
        i += len(cluster)
    return at


def _cells(line: str) -> list[int]:
    """The screen column of each code point of ``line``."""
    out: list[int] = []
    at = 0
    for cluster, width in graphemes(line):
        out.extend([at] * len(cluster))
        at += width
    return out


def _linked(row: TermRow, cell: int) -> bool:
    """Whether the cell was drawn as a hyperlink."""
    at = 0
    for span in row:
        at += cell_width(span.text)
        if cell < at:
            return span.style.link
    return False
