"""The core's side of the wire, driven by raw connections and by ``connect``
(implementations/wire/server.py, ui/client.py ``serve``).
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.implementations.wire import server as wire_server
from kelpye.implementations.wire import unix
from kelpye.implementations.wire.framing import frame, read_message
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.client import Exit, Frame, ProtocolMismatch, Server, connect, serve, start_core
from kelpye.v1 import editor_pb2 as pb
from tests.unit.interfaces.harness import HELLO, Driver, async_test, editing
from tests.unit.interfaces.ui.test_session import busy_command
from tests.unit.interfaces.ui.ui_helpers import client as active, start_prompt

pytestmark = pytest.mark.security


@asynccontextmanager
async def served(setup: Callable[[UserApi], None] | None = None) -> AsyncIterator[tuple[UserApi, Server]]:
    holder: dict[str, UserApi] = {}

    def init(api: UserApi) -> None:
        holder["api"] = api
        editing(api)
        if setup is not None:
            setup(api)

    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = await start_core(config_dir=None, init=init)
    server = await serve(core, d / "core.sock")
    try:
        yield holder["api"], server
    finally:
        await server.close()
        await core.close()
        shutil.rmtree(d, ignore_errors=True)


async def raw(server: Server) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_unix_connection(str(server.socket))


def hello_msg(width: int = 80, height: int = 24) -> bytes:
    return frame(pb.ClientMsg(hello=pb.Hello(
        protocol_version=contract.PROTOCOL_VERSION, client_name="raw", width=width, height=height,
        cell_width=8, cell_height=16, scale=1,
    )))


async def nothing_back(reader: asyncio.StreamReader) -> bool:
    """True if the connection ends without a byte (a reset counts: it
    is how a close with our Hello unread arrives).
    """
    try:
        return await reader.read() == b""
    except ConnectionResetError:
        return True


async def until_exit(reader: asyncio.StreamReader) -> pb.Exit | None:
    """Read to the end of the stream; the Exit seen, if any."""
    exit = None
    while (msg := await read_message(reader, pb.ServerMsg)) is not None:
        if msg.WhichOneof("msg") == "exit":
            exit = msg.exit
    return exit


async def attached(api: UserApi) -> bool:
    await asyncio.sleep(0.05)
    return api.active_client() is not None


# --- before the session -----------------------------------------------------------------


@pytest.mark.parametrize("peer", ["other user", "unknown"])
@async_test
async def test_other_users_are_closed_on_without_a_reply(peer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def other(sock: object) -> int:
        if peer == "unknown":
            raise OSError("can't tell")
        return unix.os.getuid() + 1

    async with served() as (_, server):
        monkeypatch.setattr(unix, "peer_uid", other)
        reader, writer = await raw(server)
        writer.write(hello_msg())
        assert await nothing_back(reader)
        writer.close()


@async_test
async def test_a_silent_connection_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contract, "HANDSHAKE_SECONDS", 0.05)
    async with served() as (_, server):
        reader, writer = await raw(server)
        assert await nothing_back(reader)
        writer.close()


@async_test
async def test_input_before_hello_is_refused_with_exit() -> None:
    async with served() as (_, server):
        reader, writer = await raw(server)
        writer.write(frame(pb.ClientMsg(text_input=pb.TextInput(text="x"))))
        exit = await until_exit(reader)
        assert exit is not None and exit.reason == "expected Hello" and exit.error
        writer.close()


@async_test
async def test_a_wrong_protocol_version_is_refused() -> None:
    async with served() as (api, server):
        remote = await connect(server.socket)
        with pytest.raises(ProtocolMismatch):
            await remote.attach(contract.Hello(**{**{f: getattr(HELLO, f) for f in HELLO.__dataclass_fields__},
                                                  "protocol_version": 1}))
        assert not await attached(api)


@async_test
async def test_too_many_connections_are_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wire_server, "MAX_CONNECTIONS", 1)
    async with served() as (_, server):
        _, first = await raw(server)
        await asyncio.sleep(0.02)
        reader, writer = await raw(server)
        assert await nothing_back(reader)
        first.close()
        writer.close()


# --- during the session -----------------------------------------------------------------


async def welcomed(server: Server, width: int = 80) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await raw(server)
    writer.write(hello_msg(width))
    msg = await read_message(reader, pb.ServerMsg)
    assert msg is not None and msg.WhichOneof("msg") == "welcome"
    return reader, writer


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (hello_msg(), "a second Hello"),
        (b"\x02\xff\xff", "undecodable ClientMsg"),
        (b"\x00", "empty or unknown ClientMsg"),
        (frame(pb.ClientMsg(key=pb.KeyEvent(key="x", modifiers=64))), "modifier bits outside Mod"),
    ],
)
@async_test
async def test_a_broken_message_ends_the_session_with_exit(data: bytes, reason: str) -> None:
    async with served() as (api, server):
        reader, writer = await welcomed(server)
        assert await attached(api)
        writer.write(data)
        exit = await until_exit(reader)
        assert exit is not None and exit.reason == reason
        assert not await attached(api)
        writer.close()


@async_test
async def test_inputs_may_follow_hello_before_welcome() -> None:
    async with served() as (api, server):
        reader, writer = await raw(server)
        writer.write(hello_msg() + frame(pb.ClientMsg(text_input=pb.TextInput(text="hi"))))
        writer.write(frame(pb.ClientMsg(key=pb.KeyEvent(key="!", text="!"))))
        while (msg := await read_message(reader, pb.ServerMsg)) is not None:
            if msg.WhichOneof("msg") == "frame" and msg.frame.last_input_seq == 2:
                break
        client = api.active_client()
        assert client is not None and client.view.buffer.text.line(0) == "hi!"  # text goes through the Keymaps
        writer.close()


@async_test
async def test_server_close_detaches_clients_and_keeps_the_core() -> None:
    async with served() as (api, server):
        remote = await connect(server.socket)
        session = await remote.attach(HELLO)
        assert await attached(api)
        await server.close()
        seen = [out async for out in session.output()]
        assert isinstance(seen[0], Frame)
        assert api.active_client() is None
        assert not server.socket.exists()
        await remote.close()
        await api.core.attach(HELLO)  # the core is still up
        await server.close()  # twice does nothing


@async_test
async def test_closing_the_core_ends_the_clients_output() -> None:
    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = await start_core(config_dir=None)
    server = await serve(core, d / "core.sock")
    try:
        remote = await connect(server.socket)
        session = await remote.attach(HELLO)
        reading = asyncio.create_task(asyncio.wait_for(_drain(session), 5))
        await asyncio.sleep(0.05)
        await core.close()
        await reading
        with pytest.raises(RuntimeError):
            await session.send(contract.WindowFocus(True))
        await remote.close()
    finally:
        await server.close()
        shutil.rmtree(d, ignore_errors=True)


async def _drain(session: contract.Session) -> None:
    async for _ in session.output():
        pass


@async_test
async def test_a_client_that_stops_reading_still_gets_the_newest_frame() -> None:
    async with served() as (api, server):
        reader, writer = await welcomed(server, width=contract.MAX_COLS)
        client = api.active_client()
        assert client is not None
        buffer = client.view.buffer
        line = "x" * 1000 + "\n"
        buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), line * 20)])
        for n in range(150):  # each Frame is ~20 KB, far more than the socket holds
            buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), f"{n:03}")])
            await asyncio.sleep(0.003)
        newest = None
        while True:
            msg = await asyncio.wait_for(read_message(reader, pb.ServerMsg), 2)
            assert msg is not None
            if msg.WhichOneof("msg") == "frame":
                newest = msg.frame
                runs = newest.views[0].lines[0].runs if newest.views and newest.views[0].lines else []
                if "".join(r.text for r in runs).startswith("149148"):
                    break
        assert newest is not None
        writer.close()


@async_test
async def test_exit_is_the_last_message() -> None:
    async with served() as (api, server):
        reader, writer = await welcomed(server)
        await asyncio.sleep(0.02)
        client = api.active_client()
        assert client is not None
        client.detach("bye")
        exit = await until_exit(reader)
        assert exit == pb.Exit(reason="bye")
        writer.close()
        assert Exit("bye") == Exit(exit.reason)


@async_test
async def test_a_client_too_far_ahead_gets_exit() -> None:
    # The reader keeps reading so a C-g is never stuck behind other inputs,
    # which bounds how far ahead a Client may get: MAX_PENDING_INPUTS
    # waiting in the core and as many again on the wire.
    events: list[str] = []
    async with served(busy_command(events)) as (api, server):
        reader, writer = await welcomed(server)
        writer.write(frame(pb.ClientMsg(key=pb.KeyEvent(key="b", text="b"))))
        while "started" not in events:
            await asyncio.sleep(0.01)
        focus = frame(pb.ClientMsg(window_focus=pb.WindowFocus(focused=True)))
        writer.write(focus * (2 * contract.MAX_PENDING_INPUTS + 10))
        exit = await asyncio.wait_for(until_exit(reader), 5)
        assert exit is not None and exit.reason == "too many inputs waiting"
        assert not await attached(api)
        writer.close()


# --- spans -----------------------------------------------------------------------------------


@async_test
async def test_wire_work_is_timed_as_core_spans() -> None:
    async with served() as (api, server):
        api.profile.start()
        remote = await connect(server.socket)
        d = Driver(await remote.attach(HELLO))
        await d.type("hi")
        await d.close()
        await remote.close()
        while api.active_client() is not None:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)  # the connection's handler finishes
        costs = {c.name: c for c in api.profile.costs() if c.name.startswith("wire.")}
        assert set(costs) == {"wire.handshake", "wire.connection", "wire.decode", "wire.encode"}
        assert {c.owner for c in costs.values()} == {"core"}
        assert costs["wire.decode"].count >= 2 and costs["wire.connection"].count == 1
        encodes = [r for root in api.profile.turns(limit=10**6) for r in api.profile.tree(root.id)
                   if r.name == "wire.encode"]
        assert encodes and all(r.parent is None for r in encodes)  # roots, shown while connected
        assert {"Frame"} <= {dict(r.attrs)["kelpye.message"] for r in encodes}
        assert all(isinstance(dict(r.attrs)["bytes"], int) for r in encodes)


@pytest.mark.security
@async_test
async def test_no_wire_spans_while_a_secret_prompt_is_active() -> None:
    async with served() as (api, server):
        remote = await connect(server.socket)
        d = Driver(await remote.attach(HELLO))
        await d.send(contract.WindowFocus(True))
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        api.profile.start()
        await d.type("kw8")
        assert [c for c in api.profile.costs() if c.name.startswith("wire.")] == []
        active(api).prompt.accept()
        assert await asyncio.wait_for(task, 5) == "kw8"
        await d.close()
        await remote.close()


@async_test
async def test_no_wire_spans_while_profiling_is_off() -> None:
    async with served() as (api, server):
        remote = await connect(server.socket)
        d = Driver(await remote.attach(HELLO))
        await d.type("hi")
        await d.close()
        await remote.close()
        assert list(api.profile.costs()) == []
