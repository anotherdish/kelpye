"""The wire thread and its hand-off to the GUI thread (ADR 0014).

Qt's loop and asyncio run in separate threads. The wire thread runs
asyncio: it attaches through the Launcher and reads ``Session.output``
into a ``Mailbox``, and writes what the GUI thread sends. The Mailbox is
the only thing both threads touch; only plain Python objects cross it.

The Mailbox keeps the core's ordering rule on the Client's side: messages
stay in order, and a Frame is dropped only when the message after it is a
newer Frame. It wakes the GUI thread once per batch (``put`` returns True
when it goes from empty to not empty), and it has a high-water mark: past
it the reader stops reading until the GUI thread drains it, so the core
sees a slow Client and coalesces Frames in its own queue (ADR 0001) while
keys and C-g still go out.

Besides the core's messages the Mailbox carries the session's lifecycle,
in order with them: ``Attached``, ``Detached`` and ``Unavailable``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path

from kelpye.desktop.interfaces.launcher import CoreUnavailable, Launcher
from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.interfaces.ui.client import (
    MAX_PENDING_INPUTS,
    AssetChunk,
    ClientId,
    ClientInput,
    ClientReport,
    Exit,
    Frame,
    Hello,
    ProtocolMismatch,
    ServerOutput,
    Session,
)

log = logging.getLogger("kelpye.desktop.wire")

MAX_ITEMS = 1024
MAX_BYTES = 32 * 1024 * 1024
"""The Mailbox's high-water mark: items, and bytes of ``AssetChunk`` data."""
RETRY_SECONDS, RETRY_EVERY = 5.0, 0.5
"""After a disconnect, how long and how often to try reattaching."""
JOIN_SECONDS = 3.0


@dataclass(frozen=True, slots=True)
class Attached:
    client: ClientId


@dataclass(frozen=True, slots=True)
class Detached:
    """The session ended. ``error`` is False only for an ``Exit`` that
    wasn't a failure: the window was closed or kelpye exited."""

    reason: str
    error: bool


@dataclass(frozen=True, slots=True)
class Unavailable:
    """No core could be reached (or started). ``log`` is a started core's log."""

    reason: str
    log: Path | None


type Message = ServerOutput | Attached | Detached | Unavailable


class Mailbox:
    """Thread-safe, ordered; see the module docstring."""

    def __init__(self, max_items: int = MAX_ITEMS, max_bytes: int = MAX_BYTES) -> None:
        self._lock = threading.Lock()
        self._items: list[Message] = []
        self._bytes = 0
        self._max_items, self._max_bytes = max_items, max_bytes

    def put(self, msg: Message) -> bool:
        """Add ``msg``; True if the Mailbox was empty."""
        with self._lock:
            empty = not self._items
            if isinstance(msg, Frame) and self._items and isinstance(self._items[-1], Frame):
                self._items[-1] = msg
            else:
                self._items.append(msg)
                if isinstance(msg, AssetChunk):
                    self._bytes += len(msg.data)
            return empty

    def full(self) -> bool:
        with self._lock:
            return len(self._items) >= self._max_items or self._bytes >= self._max_bytes

    def take_all(self) -> list[Message]:
        with self._lock:
            items, self._items, self._bytes = self._items, [], 0
            return items


class WireThread:
    """Runs the wire's asyncio loop in a daemon thread. ``wake`` is called
    from that thread whenever the Mailbox needs draining; the GUI thread
    calls ``take``, which drains it and lets the reader go on.
    """

    def __init__(self, launcher: Launcher, wake: Callable[[], None], mailbox: Mailbox | None = None,
                 tracer: OtelTracer | None = None) -> None:
        self.launcher = launcher
        self.tracer = tracer
        self.mailbox = mailbox or Mailbox()
        self._wake = wake
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="kelpye-wire", daemon=True)
        self._main: asyncio.Task[None] | None = None
        self._room = asyncio.Event()
        self._inputs: asyncio.Queue[ClientInput] = asyncio.Queue()
        self._reports: asyncio.Queue[ClientReport] = asyncio.Queue()
        self._lock = threading.Lock()
        self._sent = 0  # inputs numbered in this session, as the core numbers them
        self._pending = 0  # inputs sent and not yet written
        self._attached = False
        self.dropped = 0
        """Inputs dropped because the core wasn't reading or no core was attached."""

    # --- the GUI thread's side -------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def connect(self, hello: Hello, *, start: bool, retry: bool = False) -> None:
        """Attach (starting a core if ``start``); with ``retry``, keep trying
        for ``RETRY_SECONDS``. The outcome arrives as ``Attached`` or
        ``Unavailable``."""
        self._call(self._begin, hello, start, retry)

    def send(self, input: ClientInput) -> int:
        """Queue an input; its sequence number, or 0 if it was dropped."""
        with self._lock:
            if not self._attached or self._pending >= MAX_PENDING_INPUTS:
                self.dropped += 1
                return 0
            self._sent += 1
            self._pending += 1
            seq = self._sent
        self._call(self._inputs.put_nowait, input)
        return seq

    def report(self, report: ClientReport) -> None:
        if self._attached:
            self._call(self._reports.put_nowait, report)

    def take(self) -> list[Message]:
        items = self.mailbox.take_all()
        self._call(self._room.set)
        return items

    def _call(self, fn: Callable[..., object], *args: object) -> None:
        with contextlib.suppress(RuntimeError):  # the loop has stopped
            self._loop.call_soon_threadsafe(fn, *args)

    def stop(self) -> None:
        """Close the session and stop the thread, waiting at most ``JOIN_SECONDS``."""
        if self._thread.is_alive():
            self._call(self._shutdown)
            self._thread.join(JOIN_SECONDS)

    # --- the wire thread ----------------------------------------------------------------

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()

    def _post(self, msg: Message) -> None:
        if self.mailbox.put(msg):
            self._wake()

    def _begin(self, hello: Hello, start: bool, retry: bool) -> None:
        if self._main is not None and not self._main.done():
            return  # attached or attaching already
        self._main = self._loop.create_task(self._session(hello, start, retry), name="kelpye-wire session")

    def _shutdown(self) -> None:
        main = self._main
        if main is None or main.done():
            self._loop.stop()
            return
        main.cancel()
        main.add_done_callback(lambda _: self._loop.stop())

    async def _attach(self, hello: Hello, start: bool, retry: bool) -> Session | None:
        deadline = self._loop.time() + (RETRY_SECONDS if retry else 0)
        while True:
            try:
                with self.tracer.span("client.connect", owner="desktop") if self.tracer else nullcontext():
                    return await self.launcher.attach(hello, start=start)
            except CoreUnavailable as e:
                if self._loop.time() >= deadline:
                    self._post(Unavailable(str(e), e.log))
                    return None
            except (PermissionError, ProtocolMismatch, OSError) as e:
                self._post(Unavailable(str(e), None))
                return None
            await asyncio.sleep(RETRY_EVERY)

    async def _session(self, hello: Hello, start: bool, retry: bool) -> None:
        session = await self._attach(hello, start, retry)
        if session is None:
            return
        with self._lock:
            self._sent = self._pending = 0
            self._attached = True
        self._inputs, self._reports = asyncio.Queue(), asyncio.Queue()
        self._post(Attached(session.id))
        writers = [
            self._loop.create_task(self._write_inputs(session)),
            self._loop.create_task(self._write_reports(session)),
        ]
        last: ServerOutput | None = None
        reason, error = "the connection closed", True
        try:
            async for msg in session.output():
                last = msg
                self._post(msg)
                while self.mailbox.full():
                    self._room.clear()
                    if self.mailbox.full():
                        await self._room.wait()
            if isinstance(last, Exit):
                reason, error = last.reason, last.error
        except Exception as e:  # noqa: BLE001 - any failure is a disconnect, shown to the user
            log.warning("the session failed", exc_info=True)
            reason = str(e) or type(e).__name__
        finally:
            with self._lock:
                self._attached = False
            for t in writers:
                t.cancel()
            with contextlib.suppress(Exception):
                await session.close()
            self._post(Detached(reason, error))

    async def _write_inputs(self, session: Session) -> None:
        expected = 0
        while True:
            input = await self._inputs.get()
            expected += 1
            try:
                seq = await session.send(input)
            except RuntimeError:
                return  # the session closed
            finally:
                with self._lock:
                    self._pending -= 1
            if seq != expected:
                log.warning("input %d was numbered %d by the core", expected, seq)

    async def _write_reports(self, session: Session) -> None:
        while True:
            await session.report(await self._reports.get())

