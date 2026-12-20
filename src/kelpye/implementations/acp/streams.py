"""asyncio streams over a Host ``Process``'s pipes, which is what the ACP
SDK's byte-stream connection takes (``StreamWriter``/``StreamReader``).

Both directions apply backpressure: the writer's ``drain`` waits while more
than ``HIGH_WATER`` bytes are queued for the process's stdin, and stdout is
read from the process only while the reader's buffer has room.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

HIGH_WATER = 256 * 1024
LIMIT = 1024 * 1024
"""The reader's buffer limit; longer lines are still read whole, in parts (the SDK handles that)."""


class _WritePipe(asyncio.WriteTransport):
    """Bytes written are sent, in order, through ``send``; closing calls ``close``."""

    def __init__(self, send: Callable[[bytes], Awaitable[None]], close: Callable[[], Awaitable[None]]) -> None:
        super().__init__()
        self._send = send
        self._close = close
        self._chunks: deque[bytes] = deque()
        self._queued = 0
        self._closing = False
        self._protocol: asyncio.BaseProtocol | None = None
        self._paused = False
        self._wake = asyncio.Event()
        self._task = asyncio.get_running_loop().create_task(self._pump(), name="acp stdin")

    def set_protocol(self, protocol: asyncio.BaseProtocol) -> None:
        self._protocol = protocol

    def get_protocol(self) -> asyncio.BaseProtocol:
        assert self._protocol is not None
        return self._protocol

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return default

    def is_closing(self) -> bool:
        return self._closing

    def write(self, data: bytes | bytearray | memoryview) -> None:
        if self._closing or not data:
            return
        self._chunks.append(bytes(data))
        self._queued += len(data)
        self._wake.set()
        if self._queued > HIGH_WATER and not self._paused and isinstance(self._protocol, asyncio.Protocol):
            self._paused = True
            self._protocol.pause_writing()

    def can_write_eof(self) -> bool:
        return False

    def get_write_buffer_size(self) -> int:
        return self._queued

    def close(self) -> None:
        if not self._closing:
            self._closing = True
            self._wake.set()

    def abort(self) -> None:
        self._chunks.clear()
        self.close()

    async def _pump(self) -> None:
        try:
            while True:
                while self._chunks:
                    chunk = self._chunks.popleft()
                    await self._send(chunk)
                    self._queued -= len(chunk)
                    if self._paused and self._queued <= HIGH_WATER // 2 and isinstance(self._protocol, asyncio.Protocol):
                        self._paused = False
                        self._protocol.resume_writing()
                if self._closing:
                    break
                self._wake.clear()
                await self._wake.wait()
        except (OSError, RuntimeError):
            self._closing = True
        finally:
            if self._protocol is not None:
                self._protocol.connection_lost(None)
            with contextlib.suppress(OSError, RuntimeError):
                await self._close()


class _ReadPipe(asyncio.ReadTransport):
    """Lets ``StreamReader`` pause reading from the process while it is full."""

    def __init__(self) -> None:
        super().__init__()
        self.reading = asyncio.Event()
        self.reading.set()

    def pause_reading(self) -> None:
        self.reading.clear()

    def resume_reading(self) -> None:
        self.reading.set()

    def is_reading(self) -> bool:
        return self.reading.is_set()

    def close(self) -> None:
        self.reading.set()


def stream_writer(send: Callable[[bytes], Awaitable[None]], close: Callable[[], Awaitable[None]]) -> asyncio.StreamWriter:
    """A ``StreamWriter`` whose bytes go to ``send``."""
    loop = asyncio.get_running_loop()
    protocol = asyncio.StreamReaderProtocol(asyncio.StreamReader())
    transport = _WritePipe(send, close)
    transport.set_protocol(protocol)
    protocol.connection_made(transport)
    return asyncio.StreamWriter(transport, protocol, None, loop)


class Pipes:
    """A process's stdout as ``reader`` and its stdin as ``writer``."""

    def __init__(self, stdout: AsyncIterator[bytes], write: Callable[[bytes], Awaitable[None]],
                 close_stdin: Callable[[], Awaitable[None]]) -> None:
        self.reader = asyncio.StreamReader(limit=LIMIT)
        self._read = _ReadPipe()
        self.reader.set_transport(self._read)
        self.writer = stream_writer(write, close_stdin)
        self._task = asyncio.get_running_loop().create_task(self._pump(stdout), name="acp stdout")

    async def _pump(self, stdout: AsyncIterator[bytes]) -> None:
        try:
            async for chunk in stdout:
                self.reader.feed_data(chunk)
                await self._read.reading.wait()
        except (OSError, RuntimeError) as e:
            self.reader.set_exception(ConnectionError(str(e)))
            return
        self.reader.feed_eof()

    async def close(self) -> None:
        self.writer.close()
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        if not self.reader.at_eof():
            self.reader.feed_eof()
