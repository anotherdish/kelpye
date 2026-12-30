"""One attached Client's session: the input queue and loop, the main and
bulk output queues, and Frame scheduling (WP5, clients and interaction).

Inputs: one ordered queue per Client, each item carrying its actor (the
caller for ``Keyboard.feed`` and ``ClientContext.submit``; for the Client's
own input, whoever is the ``user`` Plugin when it is handled, which a Reload
replaces). A submit is a command run queued as input: it goes through the
Keyboard as a key bound to that command would. Each is
handled through the Keyboard, then the loop waits for the command runs it
started to settle (``ClientState.settle``). Drags are latest-wins. While a
Reload runs, input waits for it to end (``PluginManager.idle``).

Limits: an input is numbered when ``send`` is called, and ``send`` waits
while ``MAX_PENDING_INPUTS`` inputs are waiting, after a C-g has already
cancelled the running command; waiting sends are queued in the order they
were numbered. Fed keys aren't numbered and don't wait for room; a feed is
capped by ``keymap.MAX_FEED`` and the queued fed keys by ``MAX_FED_QUEUED``
instead.

A feed is one unit, as a keyboard macro is in Emacs and vim: an unbound
key, or a run that fails or is cancelled, drops the rest of its keys and
of every feed it was made inside (a recursive macro stops at its first
failure). A C-g from the Client drops every fed key still queued, before
anything else, so a runaway macro can't starve typing. When
``MAX_PENDING_OUTPUTS`` outputs are waiting, both queues are dropped for an
``Exit`` and the session closes.

Output: two queues (ui/client.py ``ServerOutput``). Building a Frame first
brings the Client's Embed instances up to date, which queues any
``EmbedOpen``/``EmbedClose`` ahead of it. An asset being served sits in the
bulk queue as one stream that yields a ``CHUNK_BYTES`` chunk each time it
reaches the front and then goes to the back, so chunks are cut only as they
are written and several assets share the queue. A Tunnel connection's
outgoing bytes are one such stream too (``send_tunnel``): data is appended
to it, cut into ``TunnelData`` as it is written, and its ``TunnelClosed``
follows the last byte, so a connection is one entry however many reads
fed it and its close never overtakes its data. Every message passes
through ``textsafe.safe_output`` as it is yielded.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.commands import KEYBOARD_QUIT
from kelpye.implementations.core.notifications import user_input
from kelpye.implementations.core.owners import Owner, secret_input
from kelpye.implementations.core.pointer import Pointer
from kelpye.implementations.textsafe import safe_output
from kelpye.interfaces import core_settings
from kelpye.interfaces.commands import files_visit
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.command import MouseRegion, MouseTarget
from kelpye.interfaces.runtime.events import (
    AppearanceChanged,
    ClientDetached,
    DetachReason,
    WindowFocusChanged,
)
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import (
    CHUNK_BYTES,
    MAX_PENDING_INPUTS,
    MAX_PENDING_OUTPUTS,
    AssetChunk,
    AssetError,
    ClientId,
    ClientInput,
    ClientReport,
    ClipboardText,
    CloseRequested,
    EmbedClose,
    EmbedOpen,
    Exit,
    Frame,
    Mouse,
    MouseKind,
    Rect,
    Resize,
    ScreencastFrame,
    ServerOutput,
    TextInput,
    TunnelAck,
    TunnelClosed,
    TunnelConnected,
    TunnelData,
    TunnelId,
    TunnelListening,
    VisitDone,
    WindowFocus,
)
from kelpye.interfaces.ui.keymap import C_G, MAX_FEED, Key, KeyChord
from kelpye.interfaces.ui.notification import Level

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.geometry import ViewBox
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.session")

_BULK = (AssetChunk, AssetError, ScreencastFrame)
_TUNNEL_REPORTS = (TunnelListening, TunnelConnected, TunnelData, TunnelAck, TunnelClosed)


class _AssetStream:
    """An asset being served: the next chunk is cut when it is written."""

    __slots__ = ("data", "offset", "sha256")

    def __init__(self, sha256: str, data: bytes) -> None:
        self.sha256, self.data, self.offset = sha256, data, 0

    def next(self) -> AssetChunk:
        start = self.offset
        self.offset = min(start + CHUNK_BYTES, len(self.data))
        return AssetChunk(self.sha256, self.data[start : self.offset])

    @property
    def done(self) -> bool:
        return self.offset >= len(self.data)


class _TunnelStream:
    """One Tunnel connection's bytes waiting to be written, then its close."""

    __slots__ = ("conn", "data", "eof", "reset", "tunnel")

    def __init__(self, tunnel: TunnelId, conn: int) -> None:
        self.tunnel, self.conn = tunnel, conn
        self.data = bytearray()
        self.eof = self.reset = False

    def next(self) -> TunnelData | TunnelClosed:
        if self.data and not self.reset:
            chunk = bytes(self.data[:CHUNK_BYTES])
            del self.data[:CHUNK_BYTES]
            return TunnelData(self.tunnel, self.conn, chunk)
        closed = TunnelClosed(self.tunnel, self.conn, reset=self.reset)
        self.data.clear()
        self.eof = self.reset = False
        return closed

    @property
    def done(self) -> bool:
        return not self.data and not self.eof and not self.reset


@dataclass(eq=False, slots=True)
class _Feed:
    """One ``Keyboard.feed`` call; ``parent`` is the feed whose key started
    the run that made this one."""

    parent: _Feed | None


@dataclass(eq=False, slots=True)
class _Submit:
    """One ``ClientContext.submit``. ``view`` None is the active View when
    its turn comes; ``outcome`` is the Future ``submit`` returned."""

    command: str
    args: Mapping[str, Any]
    view: ViewImpl | None
    outcome: asyncio.Future[Any]


@dataclass(slots=True)
class _Input:
    """One queued input. ``seq`` is None for fed keys, which carry their
    ``feed``, and for submits; ``done`` is set once a feed's last key, or a
    submit, has been handled. ``actor`` None is the ``user`` Plugin at the
    time it is handled.
    """

    seq: int | None
    input: ClientInput | _Submit
    actor: Owner | None
    feed: _Feed | None = None
    quit_only: bool = False
    done: asyncio.Future[None] | None = field(default=None)

    @property
    def fed(self) -> bool:
        return self.feed is not None


MAX_FED_QUEUED = 10 * MAX_FEED
"""Fed keys queued on one Client at once; ``Keyboard.feed`` raises past it."""


FRAME_DELAY = 0.002
"""Seconds the Frame task waits to coalesce changes made outside the input loop."""


class SessionImpl:
    """Implements ``Session``."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self._seq = 0
        self._inputs: deque[_Input] = deque()
        self._front = 0  # fed keys put ahead of later input while the current one is handled
        self._handling: _Input | None = None
        self._input_ready = asyncio.Event()
        self._input_space = asyncio.Event()
        self._line: deque[int] = deque()  # numbers of the sends waiting for room, oldest first
        self._main: deque[ServerOutput] = deque()
        self._bulk: deque[ServerOutput | _AssetStream | _TunnelStream] = deque()
        self._tunnel_streams: dict[tuple[TunnelId, int], _TunnelStream] = {}
        self._wake = asyncio.Event()
        self._dirty = asyncio.Event()
        self._frame_ids = count(1)
        self._tasks: list[asyncio.Task[Any]] = []
        self._closed = False
        self._undrawable = False  # the latest Frame couldn't be built
        self._overflowed = False
        self._pointer = Pointer(client)

    @property
    def id(self) -> ClientId:
        return self.client.id

    def start(self) -> None:
        self._tasks.append(self.core.spawn_detached(self._input_loop(), name=f"input loop of {self.id}"))
        self._tasks.append(self.core.spawn_detached(self._frame_loop(), name=f"frames of {self.id}"))

    # --- inputs ------------------------------------------------------------------------

    async def send(self, input: ClientInput) -> int:
        if self._closed:
            raise RuntimeError("the session is closed")
        quit_only = False
        if isinstance(input, Key) and input.chord == C_G:
            self._drop_fed(lambda item: True)  # a runaway macro can't hold C-g back
            running = self.client.running()
            if running is not None:
                running.cancel(KEYBOARD_QUIT)  # C-g always works, even in a busy command
                quit_only = True
        if isinstance(input, Mouse) and input.kind is MouseKind.DRAG:
            for item in list(self._inputs):
                if isinstance(item.input, Mouse) and item.input.kind is MouseKind.DRAG:
                    self._inputs.remove(item)
        # Numbered when called, and queued in that order once there is room.
        self._seq += 1
        seq = self._seq
        self._line.append(seq)
        try:
            while self._line[0] != seq or len(self._inputs) >= MAX_PENDING_INPUTS:
                self._input_space.clear()
                await self._input_space.wait()
                if self._closed:
                    raise RuntimeError("the session is closed")
        finally:
            self._line.remove(seq)
            self._input_space.set()  # the next in line may go
        self._inputs.append(_Input(seq, input, None, quit_only=quit_only))
        self._input_ready.set()
        return seq

    async def feed(self, keys: Sequence[Key], actor: Owner) -> None:
        """Queue keys as ``actor``'s input (``Keyboard.feed``). From a command
        run started by this Client's input they go ahead of later input and
        this returns at once; otherwise they go last and this returns once
        they have been handled.
        """
        if self._closed:
            raise RuntimeError("the session is closed")
        if not keys:
            return
        if sum(1 for item in self._inputs if item.fed) + len(keys) > MAX_FED_QUEUED:
            raise RuntimeError(f"more than {MAX_FED_QUEUED} fed keys are queued")
        inside = asyncio.current_task() in self.client.runs
        handling = self._handling
        batch = _Feed(handling.feed if inside and handling is not None else None)
        items = [_Input(None, k, actor, feed=batch) for k in keys]
        if inside:
            for item in items:
                self._inputs.insert(self._front, item)
                self._front += 1
            self._input_ready.set()
            return
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        items[-1].done = done
        self._inputs.extend(items)
        self._input_ready.set()
        await done

    async def submit(self, submit: _Submit, actor: Owner | None) -> None:
        """Queue a command run as ``actor``'s input (``ClientContext.submit``).
        From a command run started by this Client's input it goes ahead of
        later input and this returns at once; otherwise it goes last and this
        returns once it has been handled. Cancelled before then, it is
        withdrawn.
        """
        if self._closed:
            raise RuntimeError("the session is closed")
        if len(self._inputs) >= MAX_PENDING_INPUTS:
            raise RuntimeError(f"{MAX_PENDING_INPUTS} inputs are already queued on this Client")
        item = _Input(None, submit, actor)
        if asyncio.current_task() in self.client.runs:
            self._inputs.insert(self._front, item)
            self._front += 1
            self._input_ready.set()
            return
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        item.done = done
        self._inputs.append(item)
        self._input_ready.set()
        try:
            await done
        except asyncio.CancelledError:
            if item in self._inputs:
                self._inputs.remove(item)
                self._front = min(self._front, len(self._inputs))
                self._input_space.set()
                submit.outcome.cancel()
            raise

    async def report(self, report: ClientReport) -> None:
        if self._closed:
            return
        if isinstance(report, ClipboardText):
            self.client.clipboard_answer(report.request, report.text)
        elif isinstance(report, _TUNNEL_REPORTS):
            self.core.tunnels.report(self.client, report)
        else:
            self.core.embeds.report(self.client, report)

    async def _input_loop(self) -> None:
        if self.client.hello.visit:
            await self.core.plugins.idle.wait()
            await self._visit()
        while True:
            while not self._inputs:
                self._input_ready.clear()
                await self._input_ready.wait()
            await self.core.plugins.idle.wait()  # a Reload finishes first
            if not self._inputs:
                continue  # dropped while waiting (C-g drops fed keys)
            item = self._inputs.popleft()
            self._front = 0
            self._input_space.set()
            try:
                await self._handle(item)
            except Exception:  # noqa: BLE001 - one bad input must not stop the loop
                log.exception("handling input %s of %s failed", item.seq, self.id)
                if item.seq is not None:
                    self.client.handled_seq = item.seq
                self._draw()
            finally:
                self._handling = None
                if item.done is not None and not item.done.done():
                    item.done.set_result(None)

    def _drop_fed(self, which: Callable[[_Input], bool]) -> None:
        """Drop queued fed keys ``which`` selects; their feeds are done."""
        for item in [i for i in self._inputs if i.fed and which(i)]:
            self._inputs.remove(item)
            if item.done is not None and not item.done.done():
                item.done.set_result(None)
        self._front = min(self._front, len(self._inputs))
        self._input_space.set()

    def _end_feed(self, feed: _Feed) -> None:
        """A fed key failed: drop the rest of its feed and of the feeds it was made inside."""
        chain: set[int] = set()
        node: _Feed | None = feed
        while node is not None:
            chain.add(id(node))
            node = node.parent

        def within(item: _Input) -> bool:
            f = item.feed
            while f is not None:
                if id(f) in chain:
                    return True
                f = f.parent
            return False

        self._drop_fed(within)

    async def _handle(self, item: _Input) -> None:
        """Dispatch one input, wait for its command (or its prompt), deliver
        its Events, then send a Frame unless more input is waiting; all
        under the input's root span.
        """
        client = self.client
        if not client.secret_active and not (isinstance(item.input, Mouse) and item.input.kind is MouseKind.RELEASE):
            self.core.notifications.input(client)  # not for the click's own end
        if not (isinstance(item.input, WindowFocus) and not item.input.focused):  # leaving it isn't using it
            self.core.clients.mark_active(client)
        token = secret_input.set(client.secret_active)
        by_user = user_input.set(item.actor is None or item.actor.is_user)
        try:
            attrs: dict[str, str | int] = {"kelpye.client": str(self.id), "kelpye.input.kind": _kind(item.input)}
            if item.seq is not None:
                attrs["kelpye.input.seq"] = item.seq
            with self.core.tracer.span("input", owner="core", event=None, **attrs):
                self._handling = item
                keep = self._keeps_focus(item)
                outcome, task = self._dispatch(item)
                await client.settle()
                if keep is not None:
                    self._return_focus(keep)
                if item.feed is not None and (
                        outcome == "unbound" or (task is not None and task.done() and not task.cancelled()
                                                 and task.exception() is None and task.result() is False)):
                    self._end_feed(item.feed)
                await self.core.bus.drain()
                if item.seq is not None:
                    client.handled_seq = item.seq
                if not self._inputs:
                    with self.core.tracer.span("frame.build", owner="core"):
                        if self._draw():
                            self._dirty.clear()
        finally:
            user_input.reset(by_user)
            secret_input.reset(token)

    async def _visit(self) -> None:
        """Open the files the Client named in ``Hello.visit``, ahead of its
        first input; with ``Hello.wait``, send ``VisitDone`` once they are finished."""
        client = self.client
        hello = client.hello
        outcome: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        try:
            with self.core.tracer.span("input", owner="core", **{"kelpye.client": str(self.id), "kelpye.input.kind": "visit"}):
                client.start_run(self.core.commands.run_from_input(
                    files_visit.name, client=client, view=client.layout.active, actor=self.core.user,
                    args={"paths": list(hello.visit), "cwd": hello.cwd, "origin": "kelpye FILE (this window)"},
                    outcome=outcome))
                await client.settle()
                await self.core.bus.drain()
        except Exception:  # noqa: BLE001 - the Client still gets its window
            log.exception("visiting files for %s failed", self.id)
        if hello.wait:
            opened = outcome.result() if outcome.done() and not outcome.cancelled() and not outcome.exception() else {}
            wait = self.core.visits.wait(client, opened if isinstance(opened, dict) else {})
            wait.result.add_done_callback(lambda f: self.queue(VisitDone(f.result())))
        if not self._inputs:
            self._draw()

    def _keeps_focus(self, item: _Input) -> ViewImpl | None:
        """The View an Agent Session's submit should leave focused
        (``agent_session.focus`` is ``keep``), else None."""
        if not isinstance(item.input, _Submit) or item.actor is None or not item.actor.agent_session:
            return None
        active = self.client.layout.active
        return active if self.core.settings.get(core_settings.AGENT_FOCUS) == "keep" else None

    def _return_focus(self, view: ViewImpl) -> None:
        """The run settled: give focus back to ``view`` if the run moved it,
        except to a prompt, which gives it back itself."""
        layout = self.client.layout
        if (layout.active is not view and layout.active is not layout.prompt_view and layout.contains(view)
                and view.focusable):
            layout.focus(view)

    def _dispatch(self, item: _Input) -> tuple[str, asyncio.Task[bool] | None]:
        """What the keyboard made of the input, and the run it started."""
        client = self.client
        input = item.input
        who = item.actor if item.actor is not None else self.core.user
        if isinstance(input, _Submit):
            view = input.view if input.view is not None else client.layout.active
            if (input.view is not None and who.agent_session and client.layout.contains(view) and view.focusable
                    and self.core.settings.get(core_settings.AGENT_FOCUS) == "follow"):
                client.layout.focus(view)
            return client.keyboard.submit(input.command, input.args, view=view, who=who, outcome=input.outcome)
        if isinstance(input, Key):
            return client.keyboard.handle(input, actor=who, fed=item.fed, quit_only=item.quit_only)
        elif isinstance(input, Mouse):
            self._mouse(input, who)
        elif isinstance(input, TextInput):
            return client.keyboard.handle(input.text, actor=who)
        elif isinstance(input, Resize):
            client.size = (input.width, input.height)
            if input.dark != client.dark:
                client.dark = input.dark
                view = client.layout.active
                self.core.publish(AppearanceChanged(scope=view.scope_path, view=view.id, dark=input.dark), source="user")
            self.core.invalidate()
        elif isinstance(input, WindowFocus):
            view = client.layout.active
            client.window_focused = input.focused
            self.core.publish(WindowFocusChanged(scope=view.scope_path, view=view.id, focused=input.focused), source="user")
        elif isinstance(input, CloseRequested):
            name = self.core.settings.get(core_settings.CLOSE_COMMAND)
            client.start_run(self.core.commands.run_from_input(
                name, client=client, view=client.layout.active, actor=who))
        return "other", None

    def _mouse(self, m: Mouse, actor: Owner) -> None:
        from kelpye.implementations.core.geometry import compute

        geometry = compute(self.client)
        layout = self.client.layout
        echo = [layout.prompt_view] if layout.prompt_view is not None and layout.prompt_view.focusable else []
        hit = next((v for v in [*reversed(layout.floats()), *layout.views(), *echo]
                    if (box := geometry.views.get(v.id)) is not None and _inside(box.area, m)), None)
        view = self._pointer.route(m, hit)
        box = geometry.views.get(view.id) if view is not None else None
        if view is None or box is None:
            return
        self.client.keyboard.handle(Key(KeyChord(_mouse_key(m), m.mods)), mouse=_target(view, box, m), actor=actor)

    # --- outputs ------------------------------------------------------------------------

    def queue(self, message: ServerOutput) -> None:
        if self._closed or self._overflowed:
            return
        if isinstance(message, (TunnelData, TunnelClosed)):
            self.send_tunnel(message.tunnel, message.conn, message.data if isinstance(message, TunnelData) else b"",
                             eof=isinstance(message, TunnelClosed) and not message.reset,
                             reset=isinstance(message, TunnelClosed) and message.reset)
            return
        if isinstance(message, TunnelAck):
            for i, old in enumerate(self._main):
                if isinstance(old, TunnelAck) and (old.tunnel, old.conn) == (message.tunnel, message.conn):
                    self._main[i] = TunnelAck(message.tunnel, message.conn, old.bytes + message.bytes)
                    return
        if len(self._main) + len(self._bulk) >= MAX_PENDING_OUTPUTS:
            self._overflow()
            return
        if isinstance(message, _BULK):
            if isinstance(message, ScreencastFrame):
                for old in [m for m in self._bulk if isinstance(m, ScreencastFrame) and m.embed == message.embed]:
                    self._bulk.remove(old)
            self._bulk.append(message)
        else:
            if isinstance(message, Frame):
                for old in [m for m in self._main if isinstance(m, Frame)]:
                    self._main.remove(old)
            self._main.append(message)
        self._wake.set()

    def _overflow(self) -> None:
        """The Client fell too far behind: drop everything for an Exit, then close."""
        log.warning("%s fell more than %d outputs behind; detaching it", self.id, MAX_PENDING_OUTPUTS)
        self._overflowed = True
        self._main.clear()
        self._bulk.clear()
        self._tunnel_streams.clear()
        self._main.append(Exit("the Client fell too far behind", error=True))
        self._wake.set()
        self.core.spawn_detached(self.close("dropped"), name=f"detach {self.id}")

    def sending_asset(self, sha256: str) -> bool:
        return any(isinstance(m, _AssetStream) and m.sha256 == sha256 for m in self._bulk)

    def send_asset(self, sha256: str, data: bytes) -> None:
        """Queue a whole asset as chunks (an empty asset is one empty chunk)."""
        if self._closed or self._overflowed:
            return
        if len(self._main) + len(self._bulk) >= MAX_PENDING_OUTPUTS:
            self._overflow()
            return
        self._bulk.append(_AssetStream(sha256, data))
        self._wake.set()

    def send_tunnel(self, tunnel: TunnelId, conn: int, data: bytes = b"", *, eof: bool = False,
                    reset: bool = False) -> None:
        """Queue bytes for one Tunnel connection, then, with ``eof``, its
        half-close. ``reset`` drops what is still waiting and sends
        ``TunnelClosed(reset=True)`` instead.
        """
        if self._closed or self._overflowed or not (data or eof or reset):
            return
        stream = self._tunnel_streams.get((tunnel, conn))
        if stream is None:
            if len(self._main) + len(self._bulk) >= MAX_PENDING_OUTPUTS:
                self._overflow()
                return
            stream = self._tunnel_streams[(tunnel, conn)] = _TunnelStream(tunnel, conn)
            self._bulk.append(stream)
        if reset:
            stream.reset = True
            stream.data.clear()
        elif not stream.eof:
            stream.data += data
            stream.eof = eof
        self._wake.set()

    def _build(self) -> Frame:
        frame = self.core.frames.build(self.client, frame_id=next(self._frame_ids),
                                       last_input_seq=self.client.handled_seq)
        self.client.frame = frame
        self.core.notifications.shown(self.client)
        return frame

    def _draw(self) -> bool:
        """Queue a new Frame. False if it couldn't be built: the Client keeps
        its last one until a later Frame can be. Only the first failure in a
        row is reported, as raising a notification asks for another Frame.
        """
        try:
            frame = self._build()
        except Exception:  # noqa: BLE001 - the session outlives a Frame it can't build
            first, self._undrawable = not self._undrawable, True
            log.log(logging.ERROR if first else logging.DEBUG, "building a Frame for %s failed", self.id, exc_info=True)
            if first and not self._closed:
                token = secret_input.set(False)  # a fixed text: publish it during a secret prompt too
                try:
                    self.core.notifications.notify(
                        self.core.owner, "This window couldn't be redrawn for a while; the core's log has the error",
                        Level.ERROR, key=f"frame-{self.id}", client=self.id)
                finally:
                    secret_input.reset(token)
            return False
        self._undrawable = False
        self.queue(frame)
        return True

    def mark_dirty(self) -> None:
        self._dirty.set()

    async def _frame_loop(self) -> None:
        while True:
            await self._dirty.wait()
            await asyncio.sleep(FRAME_DELAY)
            self._dirty.clear()
            self.client.layout.recheck_focus()  # e.g. its Buffer's type changed (ui.focusable)
            await self.core.bus.drain()
            if self._closed:
                return
            if (self._handling is not None and self._handling.fed) or any(i.fed for i in self._inputs):
                continue  # a feed (macro) is still running: its last key's ``_handle`` sends the Frame
            token = secret_input.set(self.client.secret_active)
            try:
                with self.core.tracer.span("frame.build", owner="core"):
                    self._draw()
            finally:
                secret_input.reset(token)

    async def output(self) -> AsyncIterator[ServerOutput]:
        # A fresh start: what was queued about Frames and Embed instances is
        # replaced by an EmbedOpen for every placed Embed and the current Frame.
        for old in [m for m in self._main if isinstance(m, (Frame, EmbedOpen, EmbedClose))]:
            self._main.remove(old)
        self.core.embeds.reset(self.client)
        token = secret_input.set(self.client.secret_active)
        try:
            with self.core.tracer.span("frame.build", owner="core"):
                self._draw()
        finally:
            secret_input.reset(token)
        while True:
            if self._main:
                msg = self._main.popleft()
            elif self._bulk:
                item = self._bulk.popleft()
                if isinstance(item, (_AssetStream, _TunnelStream)):
                    msg = item.next()
                    if not item.done:
                        self._bulk.append(item)
                    elif isinstance(item, _TunnelStream):
                        del self._tunnel_streams[(item.tunnel, item.conn)]
                else:
                    msg = item
            elif self._closed:
                return
            else:
                self._wake.clear()
                await self._wake.wait()
                continue
            yield safe_output(msg)
            if isinstance(msg, Exit):
                return

    async def close(self, reason: DetachReason = "closed") -> None:
        """``Session.close``; the core's own callers say why (``ClientDetached``)."""
        if self._closed:
            return
        self._closed = True
        current = asyncio.current_task()
        for t in self._tasks:
            if t is not current:
                t.cancel()
        self.client.close()
        self.core.tunnels.detached(self.client)
        self.core.embeds.detached(self.client)
        self.core.clients.detached(self.client)
        self.core.notifications.detached(self.client)
        self.core.publish(ClientDetached(scope=GLOBAL_PATH, client=self.client.id, reason=reason))
        self._wake.set()
        self._input_space.set()
        for item in self._inputs:
            if isinstance(item.input, _Submit):
                item.input.outcome.cancel()
            if item.done is not None and not item.done.done():
                item.done.set_exception(RuntimeError("the session is closed"))
        for t in self._tasks:
            if t is not current:
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 - the loops end here
                    pass


def _inside(r: Rect, m: Mouse) -> bool:
    return r.top <= m.row < r.top + r.height and r.left <= m.col < r.left + r.width


def _target(view: ViewImpl, box: ViewBox, m: Mouse) -> MouseTarget:
    """What ``m`` hit in ``view``. A cell outside the View (a drag the
    Pointer routes to the View its press hit) counts as the nearest cell of
    its text area."""
    a, t = box.area, box.text
    if not _inside(a, m):
        m = replace(m, row=min(max(m.row, t.top), t.top + max(t.height, 1) - 1),
                    col=min(max(m.col, t.left), t.left + max(t.width, 1) - 1))
    row, col = m.row - a.top, m.col - a.left
    region = MouseRegion.MODE_LINE if box.mode_line and row == a.height - 1 else MouseRegion.TEXT
    pos = _text_position(view, box, m) if region is MouseRegion.TEXT else None
    return MouseTarget(view, region, pos, row, col)


def _text_position(view: ViewImpl, box: ViewBox, m: Mouse) -> Position:
    """The Buffer position drawn at ``m``'s cell, as the Frame lays the
    View out (``geometry.position_at``). A cell in the View's padding counts
    as the nearest text cell (ui/chrome.py).
    """
    from kelpye.implementations.core.geometry import layouter, position_at, walk

    t = box.text
    lay = layouter(view, max(t.width - box.gutter_width, 1))
    rows = walk(view, view.core.decorations.blocks(view), t.height, lay)
    x = max(min(m.col, t.left + t.width - 1) - t.left - box.gutter_width, 0)
    return position_at(view, rows, lay, min(m.row - t.top, t.height - 1), x)


def _kind(input: ClientInput | _Submit) -> str:
    if isinstance(input, _Submit):
        return "submit"
    if isinstance(input, Key):
        return "key"
    if isinstance(input, TextInput):
        return "text"
    if isinstance(input, Mouse):
        return "mouse"
    if isinstance(input, Resize):
        return "resize"
    if isinstance(input, WindowFocus):
        return "focus"
    return "close"


def _mouse_key(m: Mouse) -> str:
    if m.kind is MouseKind.PRESS:
        return {2: "double-", 3: "triple-"}.get(m.clicks, "") + f"mouse-{m.button}"
    if m.kind is MouseKind.RELEASE:
        return f"mouse-{m.button}-release"
    if m.kind is MouseKind.DRAG:
        return f"mouse-{m.button}-drag"
    return str(m.kind)
