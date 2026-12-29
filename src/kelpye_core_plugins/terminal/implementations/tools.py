"""The terminal Agent Tools (``plugins/terminal.py``), each its own Agent
Permission. Without ``terminal`` a tool uses its Agent Session's own terminal,
started on first use. Keys go through ``terminal--input`` and
``terminal-keys-send``, so they are checked as those Commands too.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import ClassVar

from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.terminal import MAX_HISTORY, LiveTerminal, RunResult
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye_core_plugins.terminal.implementations import shell
from kelpye_core_plugins.terminal.implementations.terminals import Terminals
from kelpye_core_plugins.terminal.interfaces import (
    AGENT_HISTORY,
    AGENT_OUTPUT_MAX,
    AGENT_READ_SCREEN,
    AGENT_RUN,
    AGENT_SEND_KEYS,
    SHELL_INTEGRATION,
)
from kelpye_core_plugins.terminal.interfaces.commands import terminal__input, terminal_keys_send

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

    async def target(args: JsonObject, ctx: ToolContext) -> LiveTerminal:
        name = args.get("terminal")
        if isinstance(name, str):
            return terms.named(name)
        return await terms.own(ctx.session)

    async def integrated(args: JsonObject, ctx: ToolContext) -> None:
        """Refuse before starting anything when shell integration is off."""
        name = args.get("terminal")
        if isinstance(name, str):
            if not terms.named(name).integrated:
                raise ValueError(f"{name} has no shell integration (terminal.shell_integration, bash, zsh or fish)")
            return
        s = terms.owned(ctx.session)
        if s is not None:
            if not s.integrated:
                raise ValueError("your terminal has no shell integration (bash, zsh or fish)")
            return
        if not ctx.api.settings.get(SHELL_INTEGRATION, ctx.session.directory):
            raise ValueError("terminal.shell_integration is off")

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
            s = await target(args, ctx)
            left = float(timeout)  # for the commands themselves: a new shell may take a while to be ready
            output_max = ctx.api.settings.get(AGENT_OUTPUT_MAX, s.start)

            async def run(line: str) -> RunResult:
                return await s.run(line, timeout=left, prompt_timeout=max(left, PROMPT_SECONDS), output_max=output_max)

            with ctx.api.span("terminal.agent-run") as span:
                if cwd is not None:
                    path = cwd
                    if s.home is not None and (cwd == "~" or cwd.startswith("~/")):
                        path = str(s.home / cwd[2:]) if len(cwd) > 2 else str(s.home)
                    if not PurePosixPath(path).is_absolute():
                        raise ValueError("cwd must be absolute or start with ~")
                    moved = await run(f"cd -- {shell.quote(path)}")
                    if moved.exit_code != 0:
                        raise ValueError(f"couldn't change to {cwd!r}")
                    left = max(0.0, left - moved.duration_ms / 1000)
                done = await run(command)
                span.set("output_chars", len(done.output))
                span.set("cut", done.cut)
            value: dict[str, Json] = {
                "terminal": s.buffer.name, "host": str(s.start.host), "cwd": done.cwd, "command": command,
                "status": "timeout" if done.timed_out else "exited", "exit_code": done.exit_code,
                "output": done.output, "cut": done.cut, "duration_ms": done.duration_ms, "untrusted": True,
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
            for rec in found:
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
            if isinstance(keys, str):
                await ctx.api.commands.run(terminal_keys_send.with_args(keys=keys, terminal=s.buffer.name))
            elif isinstance(text, str):
                await ctx.api.commands.run(terminal__input.with_args(text=text, terminal=s.buffer.name))
            await s.drained()
            return ToolResult.json({"running": (await s.foreground()).busy})

    class ReadScreen(AgentTool):
        name: ClassVar[str] = AGENT_READ_SCREEN
        description: ClassVar[str] = (
            "A terminal's screen as text (untrusted), after up to scrollback lines above it. Returns lines, "
            "cursor ([row, col] or null), cols, rows, alt_screen, running (a job holds the terminal) and "
            "exit_code (once the shell was killed or failed at startup; other exits close the terminal).")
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
            reader = s.reader
            if reader is None:
                raise ValueError(f"{s.buffer.name} hasn't started")
            more = args.get("scrollback", 0)
            assert isinstance(more, int)
            cols, rows = s.size
            screen = s.screen()
            rows = len(screen.rows) if screen is not None else rows
            cols = screen.cols if screen is not None else cols
            lines = reader.text(scrollback=more > 0).split("\n")
            lines = lines[-(rows + more):]
            cursor: Json = list(screen.cursor) if screen is not None and screen.cursor is not None else None
            value: dict[str, Json] = {
                "lines": list(lines), "cursor": cursor, "cols": cols, "rows": rows,
                "alt_screen": reader.modes.alt_screen, "running": (await s.foreground()).busy, "exit_code": s.exit_code,
                "untrusted": True,
            }
            return ToolResult.json(value)

    return Run, History, SendKeys, ReadScreen
