"""Agents kelpye launches itself (CONTEXT.md: Agent Server, Agent Session).

An Agent Server is a program the user names in ``agent.servers``
(``core_settings.AGENT_SERVERS``, user-only: only ``init.py`` names programs
that attach without asking). The core launches it for a Thread and hands it
kelpye's MCP Bridge (``bridge_server``) with a launch token, so the bridge
binds to the launched Agent Session without the attach prompt:

- Launching is the approval. ``agent-attach`` set to ``deny`` refuses it;
  ``allow`` and ``prompt`` launch without asking. An Agent Session can't
  launch one (``LaunchRefusal.AGENT_ACTOR``).
- The session is labelled ``agent:<server>#<n>`` from the configured name,
  never from what the agent reports about itself.
- A token is 32 random bytes, replaced each time a process is started for
  the session. It grants no Agent Permission: it only replaces the attach
  prompt. Unknown or replaced tokens are refused without a prompt. On a
  local Host the bridge must descend from the session's process, where the
  platform can tell (``ui/agent.py`` ``Peer.ancestors``).
- A launched session lives until it is closed (its Thread closes,
  ``agent-stop``, or the core exits). Its bridges' connections closing, or
  its process exiting or being shut down when idle (``agent.idle_seconds``),
  only unbind them; its grants, Owner Label and what it shows stay.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import NewType

from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV

ThreadId = NewType("ThreadId", str)
"""One Thread: an ACP session and its conversation with a launched agent."""
TurnId = NewType("TurnId", str)
"""One prompt turn of a Thread."""

SERVER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
"""An ``agent.servers`` key; it becomes the Owner Label ``agent:<name>#<n>``."""
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True, repr=False)
class AgentServer:
    """How to start one Agent Server. ``argv[0]`` is a program name looked
    up on the Host's PATH, or an absolute path; in an untrusted Workspace,
    one resolving inside it is refused (``hosts/programs.py``). ``env`` is
    added to the process's environment; its values are never logged or
    shown (``repr`` hides them). Raises ValueError for an empty ``argv``, a
    NUL, or an invalid variable name.
    """

    argv: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not self.argv or not all(isinstance(a, str) and a and "\0" not in a for a in self.argv):
            raise ValueError("an Agent Server's argv is non-empty strings without NUL, and at least the program")
        for k, v in self.env.items():
            if not isinstance(k, str) or not _ENV_NAME.fullmatch(k) or not isinstance(v, str) or "\0" in v:
                raise ValueError(f"invalid environment variable {k!r:.40} for an Agent Server")
        object.__setattr__(self, "argv", tuple(self.argv))
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))

    def __repr__(self) -> str:
        hidden = {k: "<hidden>" for k in self.env}
        return f"AgentServer(argv={self.argv!r}, env={hidden!r})"


class LaunchRefusal(StrEnum):
    UNKNOWN_SERVER = "unknown-server"  # not in agent.servers
    NOT_FOUND = "not-found"  # its program isn't on the Host
    INSIDE_WORKSPACE = "inside-workspace"  # its program resolves inside an untrusted Workspace
    ATTACH_DENIED = "attach-denied"  # agent.permissions denies agent-attach
    AGENT_ACTOR = "agent-actor"  # an Agent Session asked
    NO_SDK = "no-sdk"  # the ACP client library isn't installed
    TOO_MANY_SESSIONS = "too-many-sessions"  # ui_agent.MAX_SESSIONS
    AUTH_REQUIRED = "auth-required"  # the agent needs the user to log in first
    PROTOCOL = "protocol"  # the agent broke ACP or speaks an unsupported version


class LaunchRefused(Exception):
    """A launch refused for ``reason``; ``detail`` says more, never a secret."""

    def __init__(self, reason: LaunchRefusal, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True, slots=True)
class BridgeServer:
    """The MCP Bridge as a stdio MCP server for an agent (ACP ``McpServerStdio``):
    an absolute ``command`` (no PATH lookup), the socket in ``args``, and the
    launch token only in ``env``, never in ``args``, where any process could
    read it."""

    name: str
    command: str
    args: tuple[str, ...]
    env: Mapping[str, str] = field(repr=False)

    def to_acp(self) -> dict[str, object]:
        """The ACP ``session/new`` ``mcpServers`` entry."""
        return {"name": self.name, "command": self.command, "args": list(self.args),
                "env": [{"name": k, "value": v} for k, v in self.env.items()]}


def bridge_server(socket: Path, token: bytes, name: str = "kelpye") -> BridgeServer:
    """``kelpye mcp`` run by this Python (``sys.executable -m kelpye``) for the
    core at ``socket`` (made absolute), carrying ``token``. Raises ValueError
    for a token that isn't ``TOKEN_BYTES`` long."""
    if len(token) != TOKEN_BYTES:
        raise ValueError(f"a launch token is {TOKEN_BYTES} bytes")
    return BridgeServer(name, sys.executable, ("-m", "kelpye", "mcp", "--socket", str(socket.absolute())),
                        MappingProxyType({TOKEN_ENV: token.hex()}))


__all__ = [
    "SERVER_NAME", "AgentServer", "BridgeServer", "LaunchRefusal", "LaunchRefused", "ThreadId", "TurnId",
    "bridge_server",
]
