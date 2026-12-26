"""The harnesses kelpye knows how to hand its tools to. Each only builds a
command (``Harness.command``); nothing here touches the CLI's own files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from kelpye.interfaces.runtime.harness import Harness, HarnessCommand, HarnessStart


@dataclass(frozen=True, repr=False)
class ClaudeCode(Harness):
    """Claude Code. The MCP servers, and the token among them, are in a file
    only the user can read."""

    argv: tuple[str, ...] = ("claude",)
    env: Mapping[str, str] = field(default_factory=dict)
    takes_prompt: bool = True
    resume: tuple[str, ...] | None = ("--resume",)

    def command(self, start: HarnessStart) -> HarnessCommand:
        config = {"mcpServers": {s.name: {"command": s.command, "args": list(s.args), "env": dict(s.env)}
                                 for s in start.servers}}
        # Options such as --mcp-config and --add-dir take every argument after them, up to a "--".
        ending = self.ending(start) if start.resume else ("--", *self.ending(start))
        return HarnessCommand((*self.argv[1:], "--mcp-config", str(start.dir / "mcp.json"), *ending),
                              files={"mcp.json": json.dumps(config).encode()},
                              servers=tuple(s.name for s in start.servers))


@dataclass(frozen=True, repr=False)
class Codex(Harness):
    """Codex. The MCP servers are options for this run, and the variables they
    need, the token among them, are in its environment, which it passes on by
    name. It runs outside Codex's shared background server, which wouldn't
    have that environment."""

    argv: tuple[str, ...] = ("codex",)
    env: Mapping[str, str] = field(default_factory=dict)
    takes_prompt: bool = True
    resume: tuple[str, ...] | None = ("resume",)

    def command(self, start: HarnessStart) -> HarnessCommand:
        tables: list[str] = []
        env: dict[str, str] = {}
        handed: list[str] = []
        for s in start.servers:
            if any(env.get(k, v) != v for k, v in s.env.items()):
                continue  # two servers want one variable to differ, and there is one environment
            env.update(s.env)
            handed.append(s.name)
            table = ", ".join(f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in
                              (("command", s.command), ("args", list(s.args)), ("env_vars", list(s.env))))
            tables.append(f"{json.dumps(s.name)} = {{{table}}}")
        # One value, which Codex merges with the user's own servers: it splits a key at every ".", quoted or not.
        options = ("-c", f"mcp_servers={{{', '.join(tables)}}}") if tables else ()
        return HarnessCommand((*self.argv[1:], "--no-daemon", *options, *self.ending(start)), env, servers=tuple(handed))


__all__ = ["ClaudeCode", "Codex"]
