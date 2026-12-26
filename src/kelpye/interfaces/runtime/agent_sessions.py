"""Agent Sessions (CONTEXT.md): every agent working with kelpye now, behind
``PluginApi.agent_sessions``.

One attached from outside through the MCP Bridge ends when its connection
does. One kelpye launched is a harness (``runtime/harness.py``), the user's own
coding agent CLI in a live terminal, and they end together. A session's grants
and its owner end with it; kelpye keeps nothing of it after that.

The core hands a harness kelpye's MCP Bridge (``bridge_server``) with a launch
token, so the bridge joins that session without the attach prompt:

- Launching is the approval. ``agent-attach`` set to ``deny`` refuses it;
  ``allow`` and ``prompt`` launch without asking. An Agent Session can't
  launch one (``LaunchRefusal.AGENT_ACTOR``), whatever it is allowed.
- It is labelled ``agent:<name>#<n>`` from the name the user configured, never
  from what the agent reports about itself.
- A token is 32 random bytes and lives as long as the session. It grants no
  Agent Permission: it only replaces the attach prompt. The bridge must descend
  from the harness's process, where the platform can tell (``ui/agent.py``
  ``Peer.ancestors``).

Beside the bridge it is handed the MCP servers Plugins offer (``McpOffer``)
whose gates the user has turned on. The agent runs these itself: their tools
are not Agent Tools, so kelpye checks no Agent Permission and the Agent Log
doesn't show them. That is why each needs a Setting only ``init.py`` can turn
on, and says its ``consequence``. It has the servers it was started with: a
gate turned on or off later changes nothing for it. An offer that is on but
can't be used never blocks a launch: a notification says why.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, NewType

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV, Peer

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.harness import Harness
    from kelpye.interfaces.runtime.terminal import LiveTerminal

SessionId = NewType("SessionId", str)
"""One Agent Session, minted by the core and never used again."""


class HarnessState(StrEnum):
    """What a harness says it is doing, for the user to see: the agent could
    make it say anything, so nothing is decided by it."""

    WORKING = "working"
    IDLE = "idle"
    NEEDS_YOU = "needs-you"


class Delivery(StrEnum):
    QUEUED = "queued"  # the harness took it, into the running turn if there is one
    PASTED = "pasted"  # it is in the input, for the user to send


class LaunchRefusal(StrEnum):
    NOT_FOUND = "not-found"  # its program isn't on this machine
    UNTRUSTED_DECLINED = "untrusted-declined"  # it would run in, or from, an untrusted Workspace; the user said don't
    NO_CLIENT_TO_ASK = "no-client-to-ask"  # the same, with no Client to ask
    ATTACH_DENIED = "attach-denied"  # agent.permissions denies agent-attach
    AGENT_ACTOR = "agent-actor"  # an Agent Session asked
    TOO_MANY_SESSIONS = "too-many-sessions"  # ui_agent.MAX_SESSIONS
    NOT_LOCAL = "not-local"  # it would work on another Host
    STOPPED = "stopped"  # it was stopped while it started
    FAILED = "failed"  # its program or adapter couldn't be started


class LaunchRefused(Exception):
    """A launch refused for ``reason``; ``detail`` says more, never a secret."""

    def __init__(self, reason: LaunchRefusal, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason
        self.detail = detail


_SERVER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")


@dataclass(frozen=True, slots=True)
class McpServer:
    """A stdio MCP server an agent is to run. ``command`` is an absolute path
    (no PATH lookup). A secret goes only in ``env``, never in ``args``, where
    any process could read it. Raises ValueError for a relative ``command`` or
    an invalid ``name``."""

    name: str
    command: str
    args: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}), repr=False)

    def __post_init__(self) -> None:
        if not _SERVER_NAME.fullmatch(self.name):
            raise ValueError(f"invalid MCP server name {self.name!r:.40}")
        if not os.path.isabs(self.command):
            raise ValueError(f"an MCP server's command is an absolute path, not {self.command!r:.80}")


class McpUnavailable(Exception):
    """An offered MCP server can't be used now; the message tells the user why
    and what to do about it."""


BRIDGE_NAME = "kelpye"
"""The MCP Bridge's server name, which no offer may take."""


@dataclass(frozen=True, slots=True)
class McpOffer:
    """An MCP server a Plugin offers the agents kelpye launches
    (``PluginApi.offer_mcp_server``).

    ``gate`` turns it on: a global, ``user_only`` Setting that is False by
    default, so neither a Plugin, a repository nor an agent can. ``consequence``
    tells the user what an agent can do with it. ``server`` is called for each
    launch while the gate is on; it is quick, and raises McpUnavailable when
    there is nothing to run. Raises ValueError for any other kind of ``gate``,
    an empty ``consequence``, or a ``name`` that is invalid or ``BRIDGE_NAME``."""

    name: str
    gate: Setting[bool]
    consequence: str
    server: Callable[[], McpServer]

    def __post_init__(self) -> None:
        if not _SERVER_NAME.fullmatch(self.name) or self.name == BRIDGE_NAME:
            raise ValueError(f"invalid or reserved MCP server name {self.name!r:.40}")
        g = self.gate
        if g.type is not bool or g.default is not False or not g.user_only or g.read_at != "global":
            raise ValueError(f"{g.name} can't turn on an MCP server: it must be a global, user_only bool, "
                             "False by default")
        if not self.consequence:
            raise ValueError(f"the MCP server {self.name} needs a consequence")


def bridge_server(socket: Path, token: bytes, name: str = BRIDGE_NAME) -> McpServer:
    """``kelpye mcp`` run by this Python (``sys.executable -m kelpye``) for the
    core at ``socket`` (made absolute), carrying ``token``. Raises ValueError
    for a token that isn't ``TOKEN_BYTES`` long."""
    if len(token) != TOKEN_BYTES:
        raise ValueError(f"a launch token is {TOKEN_BYTES} bytes")
    return McpServer(name, sys.executable, ("-m", "kelpye", "mcp", "--socket", str(socket.absolute())),
                     MappingProxyType({TOKEN_ENV: token.hex()}))


MAX_TITLE = 200
"""Characters kept by ``clean_title``."""


def clean_title(text: str, limit: int = MAX_TITLE) -> str:
    """Untrusted display text on one line: control, format (bidirectional
    overrides, zero-width), separator and surrogate characters dropped, runs
    of whitespace made one space, cut to ``limit`` characters."""
    kept = "".join(" " if c.isspace() else c for c in text
                   if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))
    line = " ".join(kept.split())
    return line if len(line) <= limit else line[: limit - 3] + "..."


@dataclass(frozen=True, slots=True)
class AgentSessionInfo:
    """An Agent Session as it stands. ``owner`` is the ``source`` of everything
    it does, and ``label`` its Owner Label. ``directory`` is where it works:
    relative paths it gives start there; it grants nothing. ``grants`` are the
    Permissions it holds (``runtime/agent_permissions.py``).

    ``launched``: kelpye started it, so ``name`` is the one the user configured
    and ``mcp_servers`` names the offered servers it was handed. Otherwise
    ``name`` and ``version`` are self-reported, and ``peer`` is who connected.
    ``state`` is None when all that is known is that it runs."""

    id: SessionId
    name: str
    label: str  # "agent:claude-code#3"
    owner: str  # "core:agent-3"
    directory: Location
    attached_at: float  # time.time()
    launched: bool = False
    version: str = ""
    peer: Peer | None = None
    grants: frozenset[str] = frozenset()
    mcp_servers: tuple[str, ...] = ()
    state: HarnessState | None = None


@dataclass(frozen=True, slots=True)
class HarnessSession:
    """What ``AgentSessions.launch`` started."""

    session: AgentSessionInfo
    terminal: LiveTerminal


class AgentSessions(ABC):
    """The live Agent Sessions."""

    @abstractmethod
    def live(self) -> Sequence[AgentSessionInfo]:
        """Every one, oldest first."""

    @abstractmethod
    def get(self, id: SessionId) -> AgentSessionInfo | None:
        """None once it has ended."""

    @abstractmethod
    def of_source(self, source: str) -> AgentSessionInfo | None:
        """The live session with the Event ``source`` ``source``, or a sub-owner of its owner."""

    @abstractmethod
    def terminal(self, id: SessionId) -> LiveTerminal | None:
        """The terminal a launched session runs in; None for any other."""

    @abstractmethod
    async def launch(self, name: str, harness: Harness, *, directory: Location, prompt: str | None = None,
                     resume: bool = False, env: Mapping[str, str] = MappingProxyType({}),
                     scrollback_lines: int = 10_000, size: tuple[int, int] | None = None) -> HarnessSession:
        """Run ``harness`` as the Agent Session ``agent:<name>#<n>``, in a new ``HARNESS``
        terminal in ``directory`` that ends with it. ``prompt`` is its first
        question, dropped if it takes none; ``resume`` opens its own list of
        earlier conversations instead. ``env`` is added below the harness's own.

        Launching is the approval to attach. In an untrusted Workspace that isn't
        the Client's Current one, or for a program inside one, the user is asked
        first. Raises LaunchRefused."""

    @abstractmethod
    async def ask(self, id: SessionId, text: str) -> Delivery:
        """Put the user's question to a harness: in its own queue if its adapter
        can (``HARNESS_SYNC``) and takes it at once, else pasted into its input,
        unsent. What an Agent Session asks is always pasted, as only the user
        speaks as the user. A queued one the harness then drops is pasted, and the user told.
        Raises KeyError for a session that isn't a live harness, ValueError once its program has ended."""

    @abstractmethod
    async def stop(self, id: SessionId) -> None:
        """End it, with the program of one kelpye launched; one from outside is
        disconnected. An Agent Session may stop only itself (PermissionError).
        Raises KeyError for one that isn't live."""


__all__ = [
    "BRIDGE_NAME",
    "AgentSessionInfo",
    "AgentSessions",
    "Delivery",
    "HarnessSession",
    "HarnessState",
    "LaunchRefusal",
    "LaunchRefused",
    "McpOffer",
    "McpServer",
    "McpUnavailable",
    "SessionId",
    "bridge_server",
    "clean_title",
]
