"""A scriptable in-process language server, for the lsp Plugin's contracts.

``FakeLanguageServer`` is a Host ``Process`` (a ``FakeProcess``, so a
``FakeHost`` spawns it from ``programs``) speaking LSP over asyncio queues.
It frames and parses messages with its own small codec, independent of the
Plugin's, and keeps every document it is told about with its own
``apply_change``, a reference applier written from the LSP spec, so sync
tests compare against an independent reading.

``LspHost`` is a FakeHost known as ``fake`` (a remote Host) that a test can
lose; ``lsp_setup`` wires it, a server spec and a Buffer Type into a core.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from kelpye.interfaces.core_settings import HOSTS
from kelpye.interfaces.hosts.host import ChangeKind, FsChange, Host, HostUnavailable
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS, SERVERS, ServerSpec
from tests.unit.fakes.hosts import FakeHost, FakeProcess, Link
from tests.unit.interfaces.harness import editing

type Json = Any
type Handler = Callable[[Json], Json | Awaitable[Json]]

P = PurePosixPath


# --- framing ---------------------------------------------------------------------------------------


def frame(message: Json) -> bytes:
    body = json.dumps(message, ensure_ascii=False).encode()
    return b"Content-Length: %d\r\n\r\n" % len(body) + body


class Framer:
    """Bytes in, whole JSON messages out. Fails loudly: the client is trusted here."""

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[Json]:
        self._buf += data
        out = []
        while (end := self._buf.find(b"\r\n\r\n")) >= 0:
            headers = dict(
                line.split(": ", 1) for line in self._buf[:end].decode("ascii").split("\r\n"))
            length = int(headers["Content-Length"])
            if len(self._buf) < end + 4 + length:
                break
            out.append(json.loads(bytes(self._buf[end + 4:end + 4 + length])))
            del self._buf[:end + 4 + length]
        return out


# --- the reference applier -------------------------------------------------------------------------


def _line_starts(text: str) -> list[int]:
    """Offsets where lines start, breaking at ``\\r\\n``, ``\\r`` and ``\\n`` as LSP says."""
    starts, i = [0], 0
    while i < len(text):
        c = text[i]
        if c == "\r" and text[i + 1:i + 2] == "\n":
            i += 1
        if c in "\r\n":
            starts.append(i + 1)
        i += 1
    return starts


def _units(ch: str, encoding: str) -> int:
    if encoding == "utf-8":
        return len(ch.encode())
    if encoding == "utf-16":
        return 2 if ord(ch) > 0xFFFF else 1
    return 1


def offset(text: str, line: int, character: int, encoding: str) -> int:
    """The code-point offset of an LSP Position. Past a line's end is its end;
    past the last line is the end of the text."""
    starts = _line_starts(text)
    if line >= len(starts):
        return len(text)
    i = starts[line]
    if line + 1 < len(starts):
        nxt = starts[line + 1]
        end = nxt - (2 if text[nxt - 2:nxt] == "\r\n" else 1)
    else:
        end = len(text)
    n = 0
    while i < end and n < character:
        n += _units(text[i], encoding)
        i += 1
    return i


def apply_change(text: str, change: Json, encoding: str) -> str:
    """One ``TextDocumentContentChangeEvent`` applied to ``text``."""
    if "range" not in change:
        return change["text"]
    r = change["range"]
    start = offset(text, r["start"]["line"], r["start"]["character"], encoding)
    end = offset(text, r["end"]["line"], r["end"]["character"], encoding)
    if end < start:
        raise ValueError(f"inverted range {r}")
    return text[:start] + change["text"] + text[end:]


# --- the server ------------------------------------------------------------------------------------


class FakeRpcError(Exception):
    def __init__(self, code: int, message: str, data: Json = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.data = code, message, data


@dataclass
class Document:
    uri: str
    language_id: str
    version: int
    text: str


@dataclass
class Opened:
    uri: str
    language_id: str
    version: int


ENCODINGS = ("utf-32", "utf-8", "utf-16")


class FakeLanguageServer(FakeProcess):
    """An LSP server over queues. Every message the client sends is kept in
    ``received``; ``documents`` follows didOpen / didChange / didClose with
    ``apply_change``, and ``violations`` lists what a real server would
    reject (a version that doesn't increase, a change to an unopened
    document, a bad range).

    - ``encodings``: what it supports, in the client's order of offer it
      picks the first; None never announces ``positionEncoding`` (UTF-16).
    - ``answer_shutdown`` False: ``shutdown`` never gets a reply.
    - ``honour_exit`` False: ``exit`` is ignored, so only kill ends it.
    - ``on(method, fn)``: answer a request (``fn`` may be async, may raise
      ``FakeRpcError``); a plain value answers with that value.
    """

    def __init__(self, *, encodings: Sequence[str] | None = ENCODINGS, capabilities: Json = None,
                 answer_shutdown: bool = True, honour_exit: bool = True, pid: int = 4242) -> None:
        super().__init__()
        self.encodings = encodings
        self.capabilities: Json = capabilities if capabilities is not None else {
            "textDocumentSync": {"openClose": True, "change": 2, "save": {"includeText": False}},
            "hoverProvider": True,
        }
        self.answer_shutdown = answer_shutdown
        self.honour_exit = honour_exit
        self._pid = pid
        self.received: list[Json] = []
        self.documents: dict[str, Document] = {}
        self.opened: list[Opened] = []
        self.violations: list[str] = []
        self.encoding = "utf-16"
        self.initialize_params: Json = None
        self.status: int = 0
        self.exited: int | None = None
        self.handlers: dict[str, Handler] = {}
        self._framer = Framer()
        self._out: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._err: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._ended = asyncio.Event()
        self._changed = asyncio.Event()
        self._pending: dict[Json, asyncio.Future[Json]] = {}
        self._next_id = 0
        self._tasks: set[asyncio.Task[None]] = set()

    # Process ---------------------------------------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return self._pid

    async def write_stdin(self, data: bytes) -> None:
        if self.exited is not None:
            raise BrokenPipeError(32, "Broken pipe")
        for message in self._framer.feed(data):
            self._receive(message)

    async def close_stdin(self) -> None:
        self.stdin_closed = True

    async def _drain(self, queue: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
        while (chunk := await queue.get()) is not None:
            yield chunk

    def stdout(self) -> AsyncIterator[bytes]:
        return self._drain(self._out)

    def stderr(self) -> AsyncIterator[bytes]:
        return self._drain(self._err)

    async def wait(self) -> int:
        await self._ended.wait()
        assert self.exited is not None
        return self.exited

    async def kill(self) -> None:
        self.killed = True
        self.exit(-9)

    # scripting -------------------------------------------------------------------------------------

    def on(self, method: str, fn: Handler | Json) -> None:
        self.handlers[method] = fn if callable(fn) else (lambda _params, value=fn: value)

    def exit(self, status: int = 0) -> None:
        """End the process: its output ends, writes fail, ``wait`` returns ``status``."""
        if self.exited is not None:
            return
        self.exited = status
        for task in self._tasks:
            task.cancel()
        self._out.put_nowait(None)
        self._err.put_nowait(None)
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("exited"))
        self._ended.set()
        self._poke()

    def crash(self) -> None:
        self.exit(1)

    def send_raw(self, data: bytes) -> None:
        if self.exited is None:
            self._out.put_nowait(data)

    def send(self, message: Json) -> None:
        self.send_raw(frame(message))

    def notify(self, method: str, params: Json = None) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def request(self, method: str, params: Json = None) -> Json:
        """Ask the client; the result, or FakeRpcError for an error response."""
        self._next_id += 1
        id = f"s{self._next_id}"
        fut: asyncio.Future[Json] = asyncio.get_running_loop().create_future()
        self._pending[id] = fut
        self.send({"jsonrpc": "2.0", "id": id, "method": method, "params": params})
        return await fut

    def write_stderr(self, data: bytes) -> None:
        if self.exited is None:
            self._err.put_nowait(data)

    def messages(self, method: str) -> list[Json]:
        return [m for m in self.received if m.get("method") == method]

    async def wait_for(self, method: str, count: int = 1, *, timeout: float = 5.0) -> list[Json]:
        """The first ``count`` messages of ``method``, once there are that many."""

        async def until() -> list[Json]:
            while len(found := self.messages(method)) < count:
                self._changed.clear()
                await self._changed.wait()
            return found[:count]

        return await asyncio.wait_for(until(), timeout)

    async def until(self, pred: Callable[[], bool], *, timeout: float = 5.0) -> None:
        async def poll() -> None:
            while not pred():
                self._changed.clear()
                await self._changed.wait()

        await asyncio.wait_for(poll(), timeout)

    def text(self, uri: str) -> str:
        return self.documents[uri].text

    # internals -------------------------------------------------------------------------------------

    def _poke(self) -> None:
        self._changed.set()

    def _receive(self, message: Json) -> None:
        self.received.append(message)
        try:
            if "method" not in message:
                fut = self._pending.pop(message.get("id"), None)
                if fut is not None and not fut.done():
                    if "error" in message:
                        e = message["error"]
                        fut.set_exception(FakeRpcError(e["code"], e["message"], e.get("data")))
                    else:
                        fut.set_result(message.get("result"))
            elif "id" in message:
                task = asyncio.ensure_future(self._answer(message))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            else:
                self._notification(message["method"], message.get("params"))
        finally:
            self._poke()

    async def _answer(self, message: Json) -> None:
        method, params, id = message["method"], message.get("params"), message["id"]
        try:
            if method == "initialize":
                result = await self._initialize(params)
            elif method == "shutdown":
                if not self.answer_shutdown:
                    await asyncio.Event().wait()
                result = None
            elif method in self.handlers:
                result = self.handlers[method](params)
                if inspect.isawaitable(result):
                    result = await result
            else:
                raise FakeRpcError(-32601, f"no method {method}")
        except FakeRpcError as e:
            self.send({"jsonrpc": "2.0", "id": id, "error": {"code": e.code, "message": e.message, "data": e.data}})
            return
        self.send({"jsonrpc": "2.0", "id": id, "result": result})

    async def _initialize(self, params: Json) -> Json:
        self.initialize_params = params
        if "initialize" in self.handlers:
            result = self.handlers["initialize"](params)
            return await result if inspect.isawaitable(result) else result
        caps = dict(self.capabilities)
        offered = params.get("capabilities", {}).get("general", {}).get("positionEncodings") or ["utf-16"]
        if self.encodings is not None:
            self.encoding = next((e for e in offered if e in self.encodings), "utf-16")
            caps["positionEncoding"] = self.encoding
        return {"capabilities": caps, "serverInfo": {"name": "fake"}}

    def _notification(self, method: str, params: Json) -> None:
        if method == "exit":
            if self.honour_exit:
                self.exit(0)
        elif method == "textDocument/didOpen":
            d = params["textDocument"]
            if d["uri"] in self.documents:
                self.violations.append(f"opened twice: {d['uri']}")
            self.documents[d["uri"]] = Document(d["uri"], d["languageId"], d["version"], d["text"])
            self.opened.append(Opened(d["uri"], d["languageId"], d["version"]))
        elif method == "textDocument/didChange":
            d = params["textDocument"]
            doc = self.documents.get(d["uri"])
            if doc is None:
                self.violations.append(f"change to unopened {d['uri']}")
                return
            if d["version"] <= doc.version:
                self.violations.append(f"version {d['version']} after {doc.version}")
            doc.version = d["version"]
            try:
                for change in params["contentChanges"]:
                    doc.text = apply_change(doc.text, change, self.encoding)
            except ValueError as e:
                self.violations.append(str(e))
        elif method == "textDocument/didClose" and self.documents.pop(params["textDocument"]["uri"], None) is None:
            self.violations.append(f"closed unopened {params['textDocument']['uri']}")


# --- a Host and a core to run it in ---------------------------------------------------------------

HOST = HostId("fake")
SERVER = "fake"
PROGRAM = "/usr/bin/fake-ls"
LANG = BufferType("t-lang", "T-lang", parent=TEXT)
ROOT = Location(HOST, P("/ws"))


def at(path: str) -> Location:
    return Location(HOST, P(path))


class LspHost(FakeHost):
    """A FakeHost known as ``fake`` whose ``programs[PROGRAM]`` makes a
    FakeLanguageServer, configured by ``script``. ``lose`` ends it as a
    dropped connection does: every server exits and ``closed`` returns.
    Until ``reachable``, connecting to it again fails; then it comes back
    as a new connection."""

    def __init__(self, tree: Mapping[str, bytes | None | Link] | None = None,
                 script: Callable[[FakeLanguageServer], None] | None = None, **server: Any) -> None:
        tree = dict(tree if tree is not None else {
            "/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"a\n", "/ws/b.tl": b"b\n"})
        tree.setdefault("/usr", None)
        tree.setdefault("/usr/bin", None)
        tree.setdefault(PROGRAM, b"\x7fELF")
        self.script = script
        self.server_args = server
        super().__init__(tree, programs={PROGRAM: self._make})

    def _make(self) -> FakeLanguageServer:
        server = FakeLanguageServer(**self.server_args)
        if self.script is not None:
            self.script(server)
        return server

    @property
    def id(self) -> HostId:
        return HOST

    @property
    def servers(self) -> list[FakeLanguageServer]:
        return [p for p in self.processes if isinstance(p, FakeLanguageServer)]

    @property
    def server(self) -> FakeLanguageServer:
        """The newest server."""
        assert self.servers, "no server was spawned"
        return self.servers[-1]

    async def watch(self, path: PurePosixPath) -> AsyncIterator[FsChange]:
        await asyncio.Event().wait()
        yield FsChange(path, ChangeKind.MODIFIED)

    def lose(self, reason: str = "connection lost") -> None:
        for s in self.servers:
            s.exit(-1)
        self.drop(reason)

    @property
    def lost(self) -> bool:
        return self._ended.is_set()

    def reachable(self) -> None:
        self._ended = asyncio.Event()


def lsp_setup(host: Host, spec: ServerSpec | None = None, *, trusted: bool = True,
              extra: Callable[[UserApi], None | Awaitable[None]] | None = None
              ) -> Callable[[UserApi], Awaitable[None]]:
    """A core with editing keys, the lsp Plugin, ``host`` as ``fake``, ``spec``
    (default: ``PROGRAM`` found on PATH, ``.git`` markers) as ``SERVER`` for
    ``LANG`` Buffers (``*.tl``), and ``/ws`` trusted or not."""

    class Factory:
        async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
            if isinstance(host, LspHost) and host.lost:
                raise HostUnavailable(f"{id} is unreachable")
            return host

    async def setup(api: UserApi) -> None:
        editing(api)
        api.enable(LspPlugin)
        api.register_buffer_type(LANG)
        api.buffer_type_files(LANG, "*.tl")
        api.provide_hosts("t-lsp", Factory())
        api.values.set(HOSTS, {HOST: {"type": "t-lsp"}})
        api.values.set(SERVERS, {SERVER: spec or ServerSpec(("fake-ls",), (".git",), env={"PATH": "/usr/bin"})})
        api.in_scope(LANG).values.set(LANGUAGE_SERVERS, (SERVER,))
        if trusted:
            await api.workspaces.trust(ROOT, TrustSource.COMMAND)
        if extra is not None and inspect.isawaitable(result := extra(api)):
            await result

    return setup


@dataclass
class Recorder:
    """Collects values a callback is given."""

    values: list[Any] = field(default_factory=list)

    def __call__(self, value: Any) -> None:
        self.values.append(value)


def uri(path: str) -> str:
    """What a server calls ``path``: a ``file://`` URI whatever the Host."""
    from urllib.parse import quote

    return "file://" + quote(path, safe="/")


async def opened(api: UserApi, host: LspHost, path: str = "/ws/a.tl") -> tuple[Buffer, FakeLanguageServer]:
    """Open ``path`` on ``host`` and wait until its server has the document."""
    from kelpye_core_plugins.lsp.interfaces.client import Clients
    from tests.unit.interfaces.ui.ui_helpers import until

    b = await api.buffers.open(at(path))
    clients = api.service(Clients)
    await until(lambda: bool(clients.for_buffer(b)))
    server = host.server
    await server.until(lambda: uri(path) in server.documents)
    return b, server


# --- asking the Providers a client registers ---------------------------------------------------------

TEXT_SYNC = {"openClose": True, "change": 2, "save": {"includeText": False}}


def answering(api: UserApi, kind: type[Any], at: Any = None) -> list[Any]:
    """The ProviderRefs asked for ``kind`` at ``at``, best first."""
    return [i.provider for i in api.describe_providers(kind, at) if i.rank is not None]


async def provided(api: UserApi, kind: type[Any], at: Any = None) -> Any:
    """The best Provider of ``kind`` at ``at``, once there is one."""
    from tests.unit.interfaces.ui.ui_helpers import until

    await until(lambda: bool(answering(api, kind, at)))
    return answering(api, kind, at)[0]


async def ask(api: UserApi, request: Any, at: Any = None) -> Any:
    """The best answer to ``request``, or None."""
    async with api.ask(request, at=at) as asking:
        answer = await asking.first()
    return answer.value if answer is not None else None


def lsp_range(sl: int, sc: int, el: int, ec: int) -> Json:
    return {"start": {"line": sl, "character": sc}, "end": {"line": el, "character": ec}}
