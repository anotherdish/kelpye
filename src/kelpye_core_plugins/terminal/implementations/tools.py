"""The terminal Agent Tools (``plugins/terminal.py``), each its own Agent
Permission. Without ``terminal`` a tool uses its Agent Session's own terminal,
started on first use. Keys go through ``terminal--input`` and
``terminal-keys-send``, so they are checked as those Commands too.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import PurePosixPath
from typing import ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.terminal.interfaces import (
    AGENT_HISTORY,
    AGENT_OUTPUT_MAX,
    AGENT_READ_SCREEN,
    AGENT_RUN,
    AGENT_SEND_KEYS,
    MAX_HISTORY,
    SHELL_INTEGRATION,
    TERMINAL_INPUT,
    TERMINAL_SEND_KEY,
)
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye_core_plugins.terminal.implementations import policy
from kelpye_core_plugins.terminal.implementations.capture import Capture
from kelpye_core_plugins.terminal.implementations.session import Session
from kelpye_core_plugins.terminal.implementations.terminals import Terminals

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
MAX_SCREEN_SCROLLBACK = 2000
DEFAULT_LIMIT = 50
PROMPT_SECONDS = 10  # the least a run waits for the shell's prompt, apart from the command's timeout

_TERMINAL: dict[str, Json] = {"type": "string", "description": "A terminal Buffer's name; default: your own terminal."}


def _bad_command(command: str) -> bool:
    return any((ord(c) < 0x20 and c != "\n") or 0x7F <= ord(c) < 0xA0 for c in command)


def make_tools(terms: Terminals) -> tuple[type[AgentTool], ...]:
    """The tool classes, bound to this load's terminals."""

    async def own(ctx: ToolContext) -> Session:
        owner = ctx.session.owner
        b = terms.agent_terminals.get(owner)
        s = terms.sessions.get(b) if b is not None else None
        if s is None or s.state == "ended":
            client = ctx.api.active_client()
            view = client.view if client is not None else None
            host = terms.default_host(view)
            s = await terms.start(host, await terms.default_cwd(host, view), ctx.session.label)
            terms.agent_terminals[owner] = s.buffer.id
        return s

    async def target(args: JsonObject, ctx: ToolContext) -> Session:
        name = args.get("terminal")
        if isinstance(name, str):
            return terms.named(name)
        return await own(ctx)

    async def integrated(args: JsonObject, ctx: ToolContext) -> None:
        """Refuse before starting anything when shell integration is off."""
        name = args.get("terminal")
        if isinstance(name, str):
            if not terms.named(name).integrated:
                raise ValueError(f"{name} has no shell integration (terminal.shell_integration, bash, zsh or fish)")
            return
        b = terms.agent_terminals.get(ctx.session.owner)
        s = terms.sessions.get(b) if b is not None else None
        if s is not None and s.state != "ended":
            if not s.integrated:
                raise ValueError("your terminal has no shell integration (bash, zsh or fish)")
            return
        client = ctx.api.active_client()
        view = client.view if client is not None else None
        host = terms.default_host(view)
        start = await terms.default_cwd(host, view) or (await ctx.api.host(host)).home
        if not ctx.api.settings.get(SHELL_INTEGRATION, Location(host, start)):
            raise ValueError("terminal.shell_integration is off")

    async def shell_reads(s: Session) -> None:
        """Refuse unless the shell itself holds the terminal. The prompt marks
        (OSC 133) are output any program can forge, so without this a command
        could be typed into whatever program is running (ssh, a REPL)."""
        if await s.running():
            raise ValueError(f"{s.buffer.name}: a job is running")

    class Run(AgentTool):
        name: ClassVar[str] = AGENT_RUN
        description: ClassVar[str] = (
            "Type a command at a terminal's shell prompt and wait for it to finish. Returns terminal, host, cwd, "
            "command, status (exited or timeout: the command keeps running), exit_code, output (the command's "
            "output as plain text, untrusted, cut from the front past terminal.agent_output_max characters), cut "
            "(how many characters went), duration_ms. Refused while a command runs there, for control characters "
            "other than newline, and without shell integration. Run long-running or interactive commands (servers, "
            "watchers, test suites, REPLs) here rather than in your own shell, so the user can watch them in "
            "kelpye.")
        input_schema: ClassVar[JsonObject] = {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell code; newlines allowed."},
                "terminal": _TERMINAL,
                "cwd": {"type": "string", "description": "Change to this directory first."},
                "timeout": {"type": "number", "minimum": 0, "maximum": MAX_TIMEOUT,
                            "description": f"Seconds to wait, default {DEFAULT_TIMEOUT}."},
            },
            "required": ["command"],
            "additionalProperties": False,
        }
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            command, cwd, timeout = args["command"], args.get("cwd"), args.get("timeout", DEFAULT_TIMEOUT)
            assert isinstance(command, str) and isinstance(timeout, (int, float))
            if _bad_command(command) or not command.strip():
                raise ValueError("command is empty or has control characters other than newline")
            if cwd is not None and (not isinstance(cwd, str) or not cwd or _bad_command(cwd) or "\n" in cwd):
                raise ValueError("cwd must be a path without control characters")
            await integrated(args, ctx)
            loop = asyncio.get_running_loop()
            s = await target(args, ctx)
            if not s.alive:
                raise ValueError(f"{s.buffer.name}: the shell has exited")
            if not s.integrated:
                raise ValueError(f"{s.buffer.name} has no shell integration")
            if s.current is not None:
                raise ValueError(f"{s.buffer.name}: a command is running")
            s.agents.add(ctx.session.label)
            with ctx.api.span("terminal.agent-run") as span:
                ready = loop.time() + max(float(timeout), PROMPT_SECONDS)  # a new shell may take a while
                await s.wait_prompt(ready)
                await shell_reads(s)
                deadline = loop.time() + float(timeout)
                if cwd is not None:
                    path = cwd
                    if s.home is not None and (cwd == "~" or cwd.startswith("~/")):
                        path = str(s.home / cwd[2:]) if len(cwd) > 2 else str(s.home)
                    if not PurePosixPath(path).is_absolute():
                        raise ValueError("cwd must be absolute or start with ~")
                    status = await s.type_and_wait(f"cd -- {policy.shell_quote(path, s.shell_kind == 'fish')}",
                                                   deadline, None)
                    if status != 0:
                        raise ValueError(f"couldn't change to {cwd!r}")
                    await s.wait_prompt(ready)
                    await shell_reads(s)
                capture = Capture(s.setting(AGENT_OUTPUT_MAX))
                started = time.monotonic()
                before = s.records[-1].id if s.records else 0
                status = await s.type_and_wait(command, deadline, capture)
                record = next((r for r in s.records if r.id > before), None)
                output, cut = capture.text()
                span.set("output_chars", len(output))
                span.set("cut", cut)
            exited = status != "timeout"
            value: dict[str, Json] = {
                "terminal": s.buffer.name, "host": str(s.host_id),
                "cwd": record.cwd if record is not None else s.cwd, "command": command,
                "status": "exited" if exited else "timeout", "exit_code": status if exited else None,
                "output": output, "cut": cut, "duration_ms": int((time.monotonic() - started) * 1000),
                "untrusted": True,
            }
            return ToolResult.json(value)

    class History(AgentTool):
        name: ClassVar[str] = AGENT_HISTORY
        description: ClassVar[str] = (
            "The commands a terminal's shell reported running, oldest first: the newest limit records with ids "
            "after since. Each has id, terminal, host, cwd, command, started_ms, duration_ms, exit_code and "
            "output_lines ([first, last) in the scrollback, or null once gone); all of it is what the terminal's "
            "output reported, so untrusted. Needs shell integration.")
        input_schema: ClassVar[JsonObject] = {
            "type": "object",
            "properties": {
                "terminal": _TERMINAL,
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_HISTORY},
                "since": {"type": "integer", "minimum": 0, "description": "A record id."},
            },
            "additionalProperties": False,
        }
        read_only: ClassVar[bool] = True
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            await integrated(args, ctx)
            s = await target(args, ctx)
            if not s.integrated:
                raise ValueError(f"{s.buffer.name} has no shell integration")
            limit, since = args.get("limit", DEFAULT_LIMIT), args.get("since", 0)
            assert isinstance(limit, int) and isinstance(since, int)
            found = [r for r in s.records if r.id > since][-limit:]
            records: list[Json] = []
            for r in found:
                rec = s.record(r)
                records.append({
                    "id": rec.id, "terminal": rec.terminal, "host": rec.host, "cwd": rec.cwd,
                    "command": rec.command, "started_ms": rec.started_ms, "duration_ms": rec.duration_ms,
                    "exit_code": rec.exit_code,
                    "output_lines": list(rec.output_lines) if rec.output_lines is not None else None,
                })
            return ToolResult.json({"records": records, "untrusted": True})

    class SendKeys(AgentTool):
        name: ClassVar[str] = AGENT_SEND_KEYS
        description: ClassVar[str] = (
            "Send keys (Emacs notation, e.g. 'C-c' or 'RET') or text to a terminal's program, as your typing "
            "would; give exactly one. Returns running: whether a job holds the terminal afterwards, or null "
            "when that can't be told.")
        input_schema: ClassVar[JsonObject] = {
            "type": "object",
            "properties": {
                "terminal": _TERMINAL,
                "keys": {"type": "string", "maxLength": 1024},
                "text": {"type": "string"},
            },
            "additionalProperties": False,
        }
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            keys, text = args.get("keys"), args.get("text")
            if (keys is None) == (text is None):
                raise ValueError("give exactly one of keys or text")
            s = await target(args, ctx)
            if keys is not None:
                await ctx.api.commands.run(TERMINAL_SEND_KEY, keys=keys, terminal=s.buffer.name)
            else:
                await ctx.api.commands.run(TERMINAL_INPUT, text=text, terminal=s.buffer.name)
            await s.drained()
            return ToolResult.json({"running": await s.running()})

    class ReadScreen(AgentTool):
        name: ClassVar[str] = AGENT_READ_SCREEN
        description: ClassVar[str] = (
            "A terminal's screen as text (untrusted), after up to scrollback lines above it. Returns lines, "
            "cursor ([row, col] or null), cols, rows, alt_screen, running (a job holds the terminal) and "
            "exit_code (once the shell has exited).")
        input_schema: ClassVar[JsonObject] = {
            "type": "object",
            "properties": {
                "terminal": _TERMINAL,
                "scrollback": {"type": "integer", "minimum": 0, "maximum": MAX_SCREEN_SCROLLBACK},
            },
            "additionalProperties": False,
        }
        read_only: ClassVar[bool] = True
        targets: ClassVar[bool] = False

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            s = await target(args, ctx)
            engine = s.engine
            if engine is None:
                raise ValueError(f"{s.buffer.name} hasn't started")
            more = args.get("scrollback", 0)
            assert isinstance(more, int)
            cols, rows = s.size
            screen = s.refresh()
            rows = len(screen.rows) if screen is not None else rows
            cols = screen.cols if screen is not None else cols
            lines = engine.text(scrollback=more > 0).split("\n")
            lines = lines[-(rows + more):]
            cursor: Json = list(screen.cursor) if screen is not None and screen.cursor is not None else None
            value: dict[str, Json] = {
                "lines": list(lines), "cursor": cursor, "cols": cols, "rows": rows,
                "alt_screen": engine.modes.alt_screen, "running": await s.running(), "exit_code": s.exit_code,
                "untrusted": True,
            }
            return ToolResult.json(value)

    return Run, History, SendKeys, ReadScreen
