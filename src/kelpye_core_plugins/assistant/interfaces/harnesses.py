"""The harnesses kelpye knows how to hand its tools to. Each only builds a
command (``Harness.command``); nothing here touches the CLI's own files."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path

from kelpye.interfaces.runtime.agent_sessions import BRIDGE_NAME
from kelpye.interfaces.runtime.harness import Harness, HarnessCommand, HarnessStart


@dataclass(frozen=True, repr=False)
class ClaudeCode(Harness):
    """Claude Code. The MCP servers, and the token among them, are in a file
    only the user can read. ``mod``: it also loads kelpye's mod
    (``implementations/claude_mod``) for this session, which shows what Claude is
    doing, puts questions in its queue and attaches where you are to your prompts."""

    argv: tuple[str, ...] = ("claude",)
    env: Mapping[str, str] = field(default_factory=dict)
    takes_prompt: bool = True
    resume: tuple[str, ...] | None = ("--resume",)
    mod: bool = True

    def command(self, start: HarnessStart) -> HarnessCommand:
        config = {"mcpServers": {s.name: {"command": s.command, "args": list(s.args), "env": dict(s.env)}
                                 for s in start.servers}}
        # Options such as --mcp-config and --add-dir take every argument after them, up to a "--".
        ending = self.ending(start) if start.resume else ("--", *self.ending(start))
        linked = self.mod and any(s.name == BRIDGE_NAME for s in start.servers)
        mod = ("--plugin-dir", str(start.dir / "mod")) if linked else ()
        files = {"mcp.json": json.dumps(config).encode()}
        if linked:
            files |= {f"mod/{name}": data for name, data in claude_mod().items()}
        return HarnessCommand((*self.argv[1:], *mod, "--mcp-config", str(start.dir / "mcp.json"), *ending),
                              files=files, servers=tuple(s.name for s in start.servers), linked=linked)


def claude_mod() -> dict[str, bytes]:
    """kelpye's mod for Claude Code, as files. Each launch gets its own copy, as
    Claude Code writes type declarations into a mod's folder."""
    code = Path(__file__).parent.parent / "implementations" / "claude_mod" / "register.js"
    manifest = {"name": BRIDGE_NAME, "version": version("kelpye"),
                "description": "Connects this session to the kelpye editor that started it"}
    return {".claude-plugin/plugin.json": json.dumps(manifest).encode(),
            "hooks/hooks.json": json.dumps({"modules": ["./register.js"]}).encode(),
            "hooks/register.js": code.read_bytes()}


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


__all__ = ["ClaudeCode", "Codex", "claude_mod"]
