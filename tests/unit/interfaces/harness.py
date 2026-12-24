"""A core in this process for interface contract tests.

Every test sets the core up through ``start_core(init=...)``, the same path
as the user's ``init.py``, and observes it only through public interfaces:
the ``UserApi`` it was given and a Client ``Session``. No bundled Plugin is
loaded, so tests register the commands and Keymaps they need (see
``editing``).

With ``KELPYE_WIRE=socket`` in the environment, every Client attaches through
the wire instead: the core is served on a Unix socket (``serve``) and
reached with ``connect``, while ``UserApi`` stays in process. The same
tests then check that the wire changes nothing a Client can see. Agent
Sessions (``agent``) attach through the same Core as Clients.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar, cast

from kelpye.interfaces.config.scope import GLOBAL, At, Scope
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentAttached, AgentTool, ToolContext
from kelpye.interfaces.runtime.agent_permissions import ACP_PERMISSIONS, ATTACH, Glob, PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.command import Command, CommandContext, command
from kelpye.interfaces.runtime.declaration import CommandCall, abstract_command
from kelpye.interfaces.runtime.events import Event, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.agent import AgentChannel, AgentHello, JsonObject, Peer, ToolResult
from kelpye.interfaces.ui.client import (
    PROTOCOL_VERSION,
    ClientInput,
    Clipboard,
    ClipboardRead,
    ClipboardText,
    Core,
    Frame,
    Hello,
    ServerOutput,
    Session,
    ViewFrame,
    connect,
    serve,
    start_core,
)
from kelpye.interfaces.ui.keymap import ArgValue, Key, KeyBind, parse_keys
from kelpye.interfaces.ui.view import View, ViewId
from kelpye.interfaces.ui.view_type import INPUT, ViewType

HELLO = Hello(
    protocol_version=PROTOCOL_VERSION,
    client_name="test",
    width=80,
    height=24,
    cell_width=8.0,
    cell_height=16.0,
)

TIMEOUT = 10

WIRE = os.environ.get("KELPYE_WIRE", "")
if WIRE not in ("", "socket"):
    raise RuntimeError(f"KELPYE_WIRE must be unset or 'socket', not {WIRE!r}")

_client_cores: dict[int, Core] = {}

type Setup = Callable[[UserApi], None | Awaitable[None]]


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(asyncio.wait_for(coro, timeout=TIMEOUT))


def async_test[**P](fn: Callable[P, Coroutine[Any, Any, None]]) -> Callable[P, None]:
    """Run an ``async def`` test with a timeout; pytest fixtures still work."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        run(fn(*args, **kwargs))

    return wrapper


class Driver:
    """One attached Client. A background reader keeps the newest Frame and
    every other output, so tests can send input and look at the result. It
    answers ``ClipboardRead`` with ``clipboard``, the text of the last
    ``Clipboard`` it got, as a desktop's clipboard would.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self.clipboard: str | None = None
        self.frame: Frame | None = None
        self.outputs: list[ServerOutput] = []
        self._changed = asyncio.Condition()
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for out in self.session.output():
            async with self._changed:
                if isinstance(out, Frame):
                    self.frame = out
                else:
                    self.outputs.append(out)
                    if isinstance(out, Clipboard):
                        self.clipboard = out.text
                    elif isinstance(out, ClipboardRead):
                        await self.session.report(ClipboardText(out.request, self.clipboard))
                self._changed.notify_all()

    async def settle(self, seq: int) -> None:
        """Wait until every input up to ``seq`` has been fully handled."""
        async with self._changed:
            await self._changed.wait_for(
                lambda: self.frame is not None and self.frame.last_input_seq >= seq
            )

    async def send(self, input: ClientInput) -> int:
        seq = await self.session.send(input)
        await self.settle(seq)
        return seq

    async def press(self, spec: str) -> int:
        """Send each chord of ``spec`` (Emacs notation), waiting until handled."""
        seq = 0
        for chord in parse_keys(spec):
            seq = await self.send(Key(chord, chord.key if chord.printable else None))
        return seq

    async def type(self, text: str) -> int:
        """Send one printable Key per character."""
        seq = 0
        for ch in text:
            seq = await self.press("SPC" if ch == " " else ch)
        return seq

    def view_frame(self, view: ViewId) -> ViewFrame | None:
        assert self.frame is not None
        for vf in (*self.frame.views, *self.frame.floats, self.frame.echo):
            if vf.view == view:
                return vf
        return None

    def lines(self, view: ViewId) -> list[str]:
        vf = self.view_frame(view)
        assert vf is not None, f"{view} isn't in the Frame"
        return ["".join(r.text for r in line.runs) for line in vf.lines]

    def echo(self) -> str:
        assert self.frame is not None
        return "\n".join("".join(r.text for r in line.runs) for line in self.frame.echo.lines)

    async def close(self) -> None:
        await self.session.close()
        self._reader.cancel()


@asynccontextmanager
async def core(
    setup: Setup | None = None,
    *,
    attach: bool = True,
    hello: Hello = HELLO,
    state_dir: Path | None = None,
) -> AsyncIterator[tuple[UserApi, Driver | None]]:
    """A core whose ``user`` Plugin is ``setup``, with one Client attached
    unless ``attach`` is False, saving Runtime state in ``state_dir`` (None:
    in memory). The core is closed on exit.
    """
    holder: dict[str, UserApi] = {}

    async def init(api: UserApi) -> None:
        holder["api"] = api
        if setup is not None:
            result = setup(api)
            if inspect.isawaitable(result):
                await result

    c = await start_core(config_dir=None, state_dir=state_dir, init=init)
    try:
        async with _clients_core(c) as clients:
            api = holder["api"]
            _client_cores[id(api)] = clients
            driver = Driver(await clients.attach(hello)) if attach else None
            try:
                yield api, driver
            finally:
                _client_cores.pop(id(api), None)
                if driver is not None:
                    await driver.close()
    finally:
        await c.close()


@asynccontextmanager
async def _clients_core(c: Core) -> AsyncIterator[Core]:
    """The Core that Clients attach through: ``c`` itself, or a connection
    to it over a socket in wire mode.
    """
    if not WIRE:
        yield c
        return
    directory = tempfile.mkdtemp(prefix="kelpye-", dir="/tmp")  # short, for sun_path
    try:
        server = await serve(c, Path(directory) / "core.sock")
        try:
            remote = await connect(server.socket)
            try:
                yield remote
            finally:
                await remote.close()
        finally:
            await server.close()
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def clients_core(api: UserApi) -> Core:
    """The Core a test attaches further Clients through (see ``WIRE``)."""
    return _client_cores[id(api)]


def register(api: PluginApi, fn: Callable[..., Any], name: str | None = None) -> Command[Any]:
    """Make ``fn`` a Command (unless it is one), register it,
    and return it.
    """
    made = fn if isinstance(fn, Command) else command(name)(fn)
    api.register_command(made)
    return made


def cmd(name: str, **args: ArgValue) -> Any:
    """A Command known only by ``name``, for a binding: nothing need
    implement it, and a key bound to it runs whatever is registered as ``name``."""
    command = abstract_command(name, internal="--" in name)(_by_name)
    return CommandCall(command, tuple(args.items())) if args else command


def _by_name() -> None: ...


def permissions(table: Mapping[str, Policy]) -> dict[PermissionKey, Policy]:
    """``agent.permissions`` for the names and globs of ``table``."""
    def key(text: str) -> PermissionKey:
        if text.endswith("*"):
            return Glob(text)
        core = next((p for p in (ATTACH, *ACP_PERMISSIONS) if p.name == text), None)
        return core or (Tool(text) if text.startswith("agent-") else cmd(text))

    return {key(text): policy for text, policy in table.items()}


def editing(api: PluginApi) -> None:
    """A test stand-in for the bundled editing Plugins, at GLOBAL Scope:
    printable keys insert at every cursor; in the prompt View RET accepts,
    C-n / C-p move and C-g cancels (C-g is also handled by the core).
    """

    @command("t-insert")
    def t_insert(ctx: CommandContext, text: str | None = None) -> None:
        if text is None:
            text = ctx.text
        if not text:
            return
        sels = ctx.view.selections.selections
        ctx.view.buffer.apply([TextEdit(Range(s.head, s.head), text) for s in sels])

    @command("t-accept")
    def t_accept() -> None:
        client = api.active_client()
        assert client is not None
        client.prompt.accept()

    @command("t-next")
    def t_next() -> None:
        client = api.active_client()
        assert client is not None
        client.prompt.move(1)

    @command("t-prev")
    def t_prev() -> None:
        client = api.active_client()
        assert client is not None
        client.prompt.move(-1)

    for fn in (t_insert, t_accept, t_next, t_prev):
        api.register_command(fn)
    api.keymap.set_default(t_insert)
    api.keymap.bind(KeyBind("RET", t_accept))
    api.keymap.bind(KeyBind("C-n", t_next))
    api.keymap.bind(KeyBind("C-p", t_prev))


def logged[E: Event](api: PluginApi, type: type[E]) -> list[EventRecord[E]]:
    """Recent Events of ``type`` (including subclasses), oldest first."""
    return [r for r in api.events.recent(limit=10**6) if isinstance(r.event, type)]  # type: ignore[misc]


def view(api: PluginApi) -> View:
    """The active View of the most recently active Client."""
    client = api.active_client()
    assert client is not None, "no Client attached"
    return client.view


MODAL = ViewType("t-modal", parent=INPUT)
NORMAL = ViewType("normal", "normal", parent=MODAL)
INSERT = ViewType("insert", "insert", parent=MODAL)
"""An editing scheme's View Types, for tests that enable none."""


def register_types(api: PluginApi, *types: ViewType) -> None:
    """Register what isn't yet of ``types`` (default: this module's) and their parents."""
    for type in types or (NORMAL, INSERT):
        for t in reversed(type.lineage):
            if api.view_types.get(t.name) is None:
                api.register_view_type(t)


def within(api: PluginApi, at: At, *types: ViewType) -> At:
    """``at`` in exactly ``types``: a View changes its own, anything else is narrowed by them."""
    if at is not None and hasattr(at, "types"):
        v = cast("View", at)
        register_types(api, *types)
        for t in v.types:
            if all(t.family != wanted.family for wanted in types):
                v.leave(t)
        v.enter(*types)
        return v
    scope = at if isinstance(at, Scope) else getattr(at, "scope", GLOBAL)
    for t in types:
        scope &= t
    return scope


def edit(buffer: Buffer, at: Position, text: str) -> None:
    buffer.apply([TextEdit(Range(at, at), text)])


def file(tmp_path: Path, name: str, text: str | bytes = "") -> Location:
    """Write a file under ``tmp_path`` and return its local Location."""
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return Location.parse(path.as_uri())


def workspace(tmp_path: Path, settings_toml: str = "", *, marker: str = ".git") -> Path:
    """A Workspace root under ``tmp_path`` with ``marker`` and, if given,
    ``.kelpye/settings.toml``. Returns the root directory.
    """
    root = tmp_path / "ws"
    (root / marker).mkdir(parents=True, exist_ok=True)
    if settings_toml:
        (root / ".kelpye").mkdir(exist_ok=True)
        (root / ".kelpye" / "settings.toml").write_text(settings_toml, encoding="utf-8")
    return root


# --- Agent Sessions -------------------------------------------------------------

AGENT_HELLO = AgentHello(PROTOCOL_VERSION, "test-agent", "1.0")

APPROVAL_DELAY = 1.1
"""A little over the second during which accepting the attach prompt does
nothing (runtime/agent.py)."""


class EchoTool(AgentTool):
    """A test Agent Tool: returns its arguments as JSON."""

    name: ClassVar[str] = "agent-t-echo"
    description: ClassVar[str] = "Return the arguments."
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "additionalProperties": False,
    }
    read_only: ClassVar[bool] = True
    targets: ClassVar[bool] = False

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        return ToolResult.json(dict(args))


TEST_PERMISSIONS: Mapping[PermissionKey, Policy] = {Glob("agent-*"): "allow", Glob("t-*"): "allow", ATTACH: "prompt"}
"""``agent.permissions`` entries for tests whose subject isn't Agent Permissions:
Agent Tools and ``t-`` Commands run; attaching still asks."""


def allow_agents(api: UserApi, *exact: PermissionKey) -> None:
    """Merge ``TEST_PERMISSIONS``, and allow for each of ``exact`` (beating an
    exact key the starter sets), into ``agent.permissions``, from a ``setup``."""
    api.values.update(AGENT_PERMISSIONS, {**TEST_PERMISSIONS, **dict.fromkeys(exact, "allow")})


def tooled(api: UserApi) -> None:
    """``editing`` plus ``EchoTool``, so an Agent Session may attach."""
    editing(api)
    api.register_extension(EchoTool)


async def asked(api: PluginApi, attach: asyncio.Task[Any]) -> None:
    """Wait until ``attach`` is asking the user, or has ended (its
    exception, if any, is raised).
    """

    async def poll() -> None:
        while not attach.done():
            client = api.active_client()
            if client is not None and client.prompt.active is not None:
                return
            await asyncio.sleep(0.001)

    await asyncio.wait_for(poll(), 5)
    if attach.done():
        attach.result()


async def approve(driver: Driver) -> None:
    """Answer the attach prompt yes, or an Agent Permission prompt once, by the
    user's own typing: "e" leaves "yes" of no/yes, and "once" first of
    no/once/for this session."""
    await driver.type("e")
    await asyncio.sleep(APPROVAL_DELAY)
    await driver.press("RET")


async def agent(
    api: UserApi, driver: Driver, hello: AgentHello = AGENT_HELLO, *, peer: Peer | None = None
) -> AgentChannel:
    """Attach an Agent Session through ``Core.attach_agent`` (over the
    socket in wire mode) and approve it as the user.
    """
    attach = asyncio.create_task(clients_core(api).attach_agent(hello, peer=peer))
    await asked(api, attach)
    if not attach.done():
        await approve(driver)
    return await asyncio.wait_for(attach, 5)


async def session_owner(api: PluginApi, channel: AgentChannel) -> str:
    """The owner of ``channel``'s session, the ``source`` of what it does,
    from its ``AgentAttached``.
    """

    async def poll() -> str:
        while True:
            for r in logged(api, AgentAttached):
                if r.event.label == channel.label:
                    return r.event.session
            await asyncio.sleep(0.001)

    return await asyncio.wait_for(poll(), 5)


async def deny(driver: Driver) -> None:
    """Answer an attach or Agent Permission prompt no, by the user's own
    typing: "no" is selected first, and accepting waits out the delay.
    """
    await asyncio.sleep(APPROVAL_DELAY)
    await driver.press("RET")


async def prompted(api: PluginApi) -> None:
    """Wait until the active Client shows a prompt."""

    async def poll() -> None:
        while True:
            client = api.active_client()
            if client is not None and client.prompt.active is not None:
                return
            await asyncio.sleep(0.001)

    await asyncio.wait_for(poll(), 5)


def screen(driver: Driver) -> str:
    """Every line the newest Frame draws: Views, Floating Views, their mode
    lines and the Echo Area, joined with newlines.
    """
    assert driver.frame is not None
    lines: list[str] = []
    for vf in (*driver.frame.views, *driver.frame.floats, driver.frame.echo):
        lines.extend("".join(r.text for r in line.runs) for line in vf.lines)
        if vf.mode_line is not None:
            lines.append("".join(r.text for r in vf.mode_line))
    return "\n".join(lines)


def isolate_state(monkeypatch: Any, tmp_path: Path) -> Path:
    """Point ``XDG_STATE_HOME`` at a fresh directory under ``tmp_path``, so
    nothing the core keeps across restarts (e.g. Python Shell history)
    touches the user's own. Returns it.
    """
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    return state


def isolate_home(monkeypatch: Any, tmp_path: Path) -> Path:
    """Point ``HOME`` at a fresh directory under ``tmp_path``, so what is
    written under the Host's home (e.g. shell integration in
    ``~/.cache/kelpye``) and what shells read there (dotfiles) is never the
    user's own. Returns it.
    """
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    return home


def no_installed_plugins(monkeypatch: Any) -> None:
    """List no installed Plugins, so a Reload imports no package again."""
    import importlib.metadata

    real = importlib.metadata.entry_points

    def entry_points(**kw: Any) -> Any:
        return importlib.metadata.EntryPoints([]) if kw.get("group") == "kelpye.plugins" else real(**kw)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)
