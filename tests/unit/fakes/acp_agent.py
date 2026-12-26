"""A scripted ACP agent (``ScriptedAgent``) and ``AgentProcess``, a Host
``Process`` running one in this process over in-memory pipes, so a
``FakeHost`` can launch it (``FakeHost.programs[path] = lambda: AgentProcess(...)``).

Each ``session/prompt`` runs the script's next turn, a list of steps; the
agent records what it received and the outcomes of its asks in ``seen``.
``acp_agent_main.py`` runs the same agent as a real program.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from acp import PROTOCOL_VERSION, RequestError, run_agent, schema

from kelpye.implementations.acp.streams import stream_writer


@dataclass(frozen=True)
class Say:
    text: str


@dataclass(frozen=True)
class Think:
    text: str


@dataclass(frozen=True)
class Tool:
    """A ``tool_call``; with ``update``, a ``tool_call_update`` sending only the fields given.
    ``locations`` are paths, each optionally ``path:line``."""

    call_id: str
    kind: str | None = None
    title: str | None = None
    status: str | None = None
    locations: tuple[str, ...] | None = None
    text: str | None = None
    update: bool = False


@dataclass(frozen=True)
class Ask:
    """``session/request_permission`` for ``call_id``; ``options`` are kinds, offered in that order."""

    call_id: str
    kind: str = "edit"
    title: str = "Edit a file"
    name: str | None = None
    options: tuple[str, ...] = ("allow_always", "allow_once", "reject_once", "reject_always")


@dataclass(frozen=True)
class Plan:
    items: tuple[tuple[str, str], ...]  # (text, status)


@dataclass(frozen=True)
class Title:
    text: str


@dataclass(frozen=True)
class Commands:
    """``available_commands_update``: ``(name, description, hint)``; no input with an empty hint."""

    items: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Used:
    """``usage_update``."""

    used: int
    size: int
    cost: float | None = None


@dataclass(frozen=True)
class Steered:
    """Wait until a message is added to the turn, or it is cancelled."""


@dataclass(frozen=True)
class Do:
    """The agent does something itself, such as changing files."""

    act: Callable[[], object]


@dataclass(frozen=True)
class Hang:
    """Wait until the turn is cancelled."""


@dataclass(frozen=True)
class Stop:
    reason: str = "end_turn"


@dataclass(frozen=True)
class CallKelpye:
    """Call kelpye's Agent Tool ``tool`` through the MCP Bridge entry this session was given."""

    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Crash:
    status: int = 1


type Step = Say | Think | Tool | Ask | Plan | Title | Commands | Used | Steered | Do | Hang | Stop | CallKelpye | Crash
STEPS: dict[str, type[Any]] = {c.__name__: c for c in (Say, Think, Tool, Ask, Plan, Title, Commands, Used, Steered, Hang, Stop, CallKelpye,
                                                         Crash)}


@dataclass
class Script:
    """``turns`` are used one per prompt, then an empty turn; ``history`` is
    replayed by ``session/load``; ``opening`` is sent before ``session/new``
    is answered; ``steering`` takes messages into a running turn; ``sessions`` are what ``session/list``
    pages, one per page."""

    turns: list[list[Step]] = field(default_factory=list)
    history: list[Step] = field(default_factory=list)
    opening: list[Step] = field(default_factory=list)
    sessions: list[tuple[str, str]] = field(default_factory=list)  # (id, title)
    steering: bool = False
    cursors: bool = False  # names a cursor at the end of each turn, and one before each prompt but the first
    close: bool = False
    embedded_context: bool = False
    load: bool = False
    resume: bool = False
    listing: bool = False
    delete: bool = False
    auth_required: bool = False
    modes: tuple[str, ...] = ()

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Script:
        def steps(raw: Sequence[Mapping[str, Any]]) -> list[Step]:
            out = []
            for s in raw:
                args = {k: tuple(v) if isinstance(v, list) else v for k, v in s.items() if k != "step"}
                if "items" in args:
                    args["items"] = tuple(tuple(i) for i in args["items"])
                out.append(STEPS[s["step"]](**args))
            return out

        flags = {k: v for k, v in data.items() if k not in ("turns", "history", "sessions", "record")}
        return cls(turns=[steps(t) for t in data.get("turns", [])], history=steps(data.get("history", [])),
                   sessions=[tuple(s) for s in data.get("sessions", [])], **flags)


def _location(spec: str) -> schema.ToolCallLocation:
    path, _, line = spec.rpartition(":")
    if path and line.isdigit():
        return schema.ToolCallLocation(path=path, line=int(line))
    return schema.ToolCallLocation(path=spec)


type Bridge = Callable[[schema.McpServerStdio, str, Mapping[str, Any]], Awaitable[Any]]


class ScriptedAgent:
    """An ``acp.Agent`` playing ``script``. ``bridge`` calls a kelpye tool
    through an MCP Bridge entry, for ``CallKelpye``."""

    def __init__(self, script: Script, bridge: Bridge | None = None) -> None:
        self.script = script
        self.bridge = bridge
        self.conn: Any = None
        self.process: AgentProcess | None = None
        self.seen: dict[str, list[Any]] = {k: [] for k in (
            "initialize", "new", "load", "resume", "list", "delete", "prompt", "steer", "cancel", "asks", "kelpye", "mode", "fork", "close")}
        self.mcp: dict[str, list[Any]] = {}
        self.named: set[tuple[str, str]] = set()  # (session, cursor)
        self._cancelled: dict[str, asyncio.Event] = {}
        self._steered: dict[str, asyncio.Event] = {}  # of each running turn
        self._ids = itertools.count(1)

    def on_connect(self, conn: Any) -> None:
        self.conn = conn

    # --- lifecycle ---------------------------------------------------------------------------

    async def initialize(self, protocol_version: int, client_capabilities: Any = None, client_info: Any = None,
                         **kwargs: Any) -> schema.InitializeResponse:
        self.seen["initialize"].append(client_capabilities)
        s = self.script
        sessions = schema.SessionCapabilities(
            list=schema.SessionListCapabilities() if s.listing else None,
            resume=schema.SessionResumeCapabilities() if s.resume else None,
            close=schema.SessionCloseCapabilities() if s.close else None,
            delete=schema.SessionDeleteCapabilities() if s.delete else None)
        caps = schema.AgentCapabilities(
            load_session=s.load, prompt_capabilities=schema.PromptCapabilities(embedded_context=s.embedded_context),
            session_capabilities=sessions)
        return schema.InitializeResponse(protocol_version=PROTOCOL_VERSION, agent_capabilities=caps,
                                         auth_methods=[schema.AuthMethodAgent(id="login", name="Log in with a browser")],
                                         field_meta={"steering": {"supported": True}} if s.steering else None)

    def _modes(self) -> schema.SessionModeState | None:
        if not self.script.modes:
            return None
        return schema.SessionModeState(current_mode_id=self.script.modes[0], available_modes=[
            schema.SessionMode(id=m, name=m.title()) for m in self.script.modes])

    async def new_session(self, cwd: str, mcp_servers: list[Any] | None = None, **kwargs: Any) -> schema.NewSessionResponse:
        if self.script.auth_required:
            raise RequestError.auth_required()
        id = f"s{next(self._ids)}"
        self.seen["new"].append((cwd, list(mcp_servers or [])))
        self.mcp[id] = list(mcp_servers or [])
        for step in self.script.opening:
            await self._step(id, step)
        return schema.NewSessionResponse(session_id=id, modes=self._modes())

    async def load_session(self, cwd: str, session_id: str, mcp_servers: list[Any] | None = None,
                           **kwargs: Any) -> schema.LoadSessionResponse:
        self.seen["load"].append((cwd, session_id, list(mcp_servers or [])))
        self.mcp[session_id] = list(mcp_servers or [])
        for step in self.script.history:
            await self._step(session_id, step)
        if self.script.cursors:
            await self._name(session_id, "after:history")
        return schema.LoadSessionResponse(modes=self._modes())

    async def resume_session(self, session_id: str, cwd: str, mcp_servers: list[Any] | None = None,
                             **kwargs: Any) -> schema.ResumeSessionResponse:
        self.seen["resume"].append((cwd, session_id, list(mcp_servers or [])))
        self.mcp[session_id] = list(mcp_servers or [])
        return schema.ResumeSessionResponse(modes=self._modes())

    async def fork_session(self, session_id: str, cwd: str, cursor_id: str | None = None,
                           mcp_servers: list[Any] | None = None, **kwargs: Any) -> schema.ForkSessionResponse:
        self.seen["fork"].append((session_id, cursor_id))
        if (session_id, cursor_id) not in self.named:
            raise RequestError.invalid_params({"cursorId": cursor_id})
        id = f"s{next(self._ids)}"
        self.mcp[id] = list(mcp_servers or [])
        return schema.ForkSessionResponse(session_id=id, modes=self._modes())

    async def close_session(self, session_id: str, **kwargs: Any) -> schema.CloseSessionResponse:
        self.seen["close"].append(session_id)
        return schema.CloseSessionResponse()

    async def _name(self, sid: str, cursor: str) -> None:
        self.named.add((sid, cursor))
        await self._update(sid, schema.SessionUpdateCursorUpdate(
            session_update="cursor_update", cursor_id=cursor,
            capabilities=schema.CursorCapabilities(fork=schema.CursorForkCapabilities()),
            anchor=schema.CursorAnchor2(type="agent_message", message_id="m", position="after")))

    async def list_sessions(self, cwd: str | None = None, cursor: str | None = None,
                            **kwargs: Any) -> schema.ListSessionsResponse:
        self.seen["list"].append((cwd, cursor))
        at = int(cursor or 0)
        page = self.script.sessions[at:at + 1]
        more = str(at + 1) if at + 1 < len(self.script.sessions) else None
        return schema.ListSessionsResponse(
            sessions=[schema.SessionInfo(session_id=i, cwd=cwd or "/", title=t) for i, t in page], next_cursor=more)

    async def delete_session(self, session_id: str, **kwargs: Any) -> schema.DeleteSessionResponse:
        self.seen["delete"].append(session_id)
        return schema.DeleteSessionResponse()

    async def set_session_mode(self, session_id: str, mode_id: str, **kwargs: Any) -> schema.SetSessionModeResponse:
        self.seen["mode"].append(mode_id)
        return schema.SetSessionModeResponse()

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        self.seen["cancel"].append(session_id)
        self._cancelled.setdefault(session_id, asyncio.Event()).set()

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "session/steering" or not self.script.steering:
            raise RequestError.method_not_found(method)
        self.seen["steer"].append((params["sessionId"], params["prompt"], params.get("_meta")))
        running = self._steered.get(params["sessionId"])
        if running is None:
            return {"outcome": "promptRequired", "reason": "noRunningTurn"}
        running.set()
        return {"outcome": "injected"}

    # --- turns ------------------------------------------------------------------------------

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> schema.PromptResponse:
        self.seen["prompt"].append((session_id, prompt, kwargs))
        self._cancelled[session_id] = asyncio.Event()
        self._steered[session_id] = asyncio.Event()
        steps = self.script.turns.pop(0) if self.script.turns else []
        n = len(self.seen["prompt"])
        if self.script.cursors and n > 1:
            await self._name(session_id, f"before:{n}")
        stop = "end_turn"
        for step in steps:
            result = await self._step(session_id, step)
            if result is not None:
                stop = result
                break
        del self._steered[session_id]
        if self.script.cursors and any(isinstance(s, Say) for s in steps):
            await self._name(session_id, f"after:{n}")
        return schema.PromptResponse(stop_reason=stop)

    async def _update(self, session_id: str, update: Any) -> None:
        await self.conn.session_update(session_id=session_id, update=update)

    async def _step(self, sid: str, step: Step) -> str | None:
        match step:
            case Say(text):
                await self._update(sid, schema.AgentMessageChunk(
                    session_update="agent_message_chunk", content=schema.TextContentBlock(type="text", text=text)))
            case Think(text):
                await self._update(sid, schema.AgentThoughtChunk(
                    session_update="agent_thought_chunk", content=schema.TextContentBlock(type="text", text=text)))
            case Tool(call_id, kind, title, status, locations, text, update):
                fields: dict[str, Any] = {"tool_call_id": call_id}
                if kind is not None:
                    fields["kind"] = kind
                if title is not None:
                    fields["title"] = title
                if status is not None:
                    fields["status"] = status
                if locations is not None:
                    fields["locations"] = [_location(p) for p in locations]
                if text is not None:
                    fields["content"] = [schema.ContentToolCallContent(
                        type="content", content=schema.TextContentBlock(type="text", text=text))]
                if update:
                    await self._update(sid, schema.ToolCallProgress(session_update="tool_call_update", **fields))
                else:
                    fields.setdefault("title", "")
                    await self._update(sid, schema.ToolCallStart(session_update="tool_call", **fields))
            case Ask(call_id, kind, title, name, options):
                offered = [schema.PermissionOption(option_id=k, name=k, kind=k) for k in options]
                tool_call = schema.ToolCallUpdate(tool_call_id=call_id, kind=kind, title=title, name=name)
                response = await self.conn.request_permission(session_id=sid, tool_call=tool_call, options=offered)
                outcome = response.outcome
                self.seen["asks"].append(outcome.option_id if isinstance(outcome, schema.AllowedOutcome)
                                         else "cancelled")
            case Plan(items):
                await self._update(sid, schema.AgentPlanUpdate(session_update="plan", entries=[
                    schema.PlanEntry(content=t, status=s, priority="medium") for t, s in items]))
            case Title(text):
                await self._update(sid, schema.SessionInfoUpdate(session_update="session_info_update", title=text))
            case Commands(items):
                await self._update(sid, schema.AvailableCommandsUpdate(
                    session_update="available_commands_update", available_commands=[schema.AvailableCommand(
                        name=n, description=d, input=schema.AvailableCommandInput(schema.UnstructuredCommandInput(
                            hint=h)) if h else None) for n, d, h in items]))
            case Used(used, size, cost):
                await self._update(sid, schema.UsageUpdate(
                    session_update="usage_update", used=used, size=size,
                    cost=schema.Cost(amount=cost, currency="USD") if cost is not None else None))
            case Steered():
                waits = [asyncio.ensure_future(e.wait()) for e in (self._steered[sid], self._cancelled[sid])]
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                for w in waits:
                    w.cancel()
                if self._cancelled[sid].is_set():
                    return "cancelled"
            case Do(act):
                act()
            case Hang():
                await self._cancelled.setdefault(sid, asyncio.Event()).wait()
                return "cancelled"
            case Stop(reason):
                return reason
            case CallKelpye(tool, args):
                entry = next(e for e in self.mcp[sid] if e.name == "kelpye")
                assert self.bridge is not None
                self.seen["kelpye"].append(await self.bridge(entry, tool, args))
            case Crash(status):
                assert self.process is not None
                self.process.crash(status)
                await asyncio.Event().wait()
        return None


class AgentProcess:
    """A Host ``Process`` running ``agent`` in this process."""

    pids = itertools.count(40000)

    def __init__(self, agent: ScriptedAgent) -> None:
        self.agent = agent
        agent.process = self
        self._pid = next(self.pids)
        self._stdin = asyncio.StreamReader()
        self._out: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.status: int | None = None
        self._exited = asyncio.Event()
        writer = stream_writer(self._out.put, self._eof)
        self._task = asyncio.get_running_loop().create_task(run_agent(agent, writer, self._stdin, use_unstable_protocol=True))

    @property
    def pid(self) -> int | None:
        return self._pid

    @property
    def killed(self) -> bool:
        return self.status == -9

    async def _eof(self) -> None:
        self._end(0)

    def _end(self, status: int) -> None:
        if self.status is not None:
            return
        self.status = status
        self._out.put_nowait(None)
        self._stdin.feed_eof()
        self._task.cancel()
        self._exited.set()

    def crash(self, status: int = 1) -> None:
        self._end(status)

    async def write_stdin(self, data: bytes) -> None:
        if self.status is not None:
            raise BrokenPipeError("the agent exited")
        self._stdin.feed_data(data)

    async def close_stdin(self) -> None:
        if not self._stdin.at_eof():
            self._stdin.feed_eof()

    async def stdout(self) -> AsyncIterator[bytes]:
        while (chunk := await self._out.get()) is not None:
            yield chunk

    async def stderr(self) -> AsyncIterator[bytes]:
        return
        yield b""

    async def wait(self) -> int:
        await self._exited.wait()
        assert self.status is not None
        return self.status

    async def kill(self) -> None:
        self._end(-9)
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._task
