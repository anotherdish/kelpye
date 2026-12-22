"""The seam between Threads (``manager.py``) and what talks to an agent: the
ACP backend (``implementations/acp``) today. Private to the core.

A ``BackendConnection`` is one running agent, shared by the Threads of one
Agent Server on one Host; a ``BackendSession`` is one of its sessions. The
backend reports what the agent sends through the session's ``BackendSink``
in kelpye's terms; how updates fold into entries is the sink's (``model.py``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Protocol

from kelpye.interfaces.runtime.agent_threads import (
    BridgeServer,
    EntryKind,
    ForkPoint,
    NoticeLevel,
    PermissionOutcome,
    PlanItem,
    RemotePage,
    StopReason,
    ThreadCommand,
    ThreadOption,
    ToolContent,
    ToolKind,
    ToolLocation,
    ToolStatus,
    Usage,
)
from kelpye.interfaces.runtime.content import Capabilities, Part

MODE_OPTION = "mode"
"""The ``ThreadOption`` id of an agent's session mode when it offers modes
rather than config options."""


@dataclass(frozen=True, slots=True)
class ToolPatch:
    """A tool call as reported: fields left None weren't sent and stay as they were."""

    call_id: str
    tool: ToolKind | None = None
    title: str | None = None
    status: ToolStatus | None = None
    locations: tuple[ToolLocation, ...] | None = None
    content: tuple[ToolContent, ...] | None = None


class BackendSink(Protocol):
    """Where a session's updates go."""

    def message(self, kind: EntryKind, text: str, message_id: str | None = None) -> None:
        """A chunk of a ``USER_MESSAGE``, ``AGENT_MESSAGE`` or ``THOUGHT``."""
        ...

    def tool(self, patch: ToolPatch) -> None: ...

    def plan(self, items: Sequence[PlanItem]) -> None:
        """The whole current plan."""
        ...

    def notice(self, level: NoticeLevel, text: str) -> None: ...

    def info(self, *, title: str | None = None, options: Sequence[ThreadOption] | None = None,
             commands: Sequence[ThreadCommand] | None = None, usage: Usage | None = None) -> None:
        """What changed of the session, whole; None: unchanged."""
        ...

    def cursor(self, id: str, can_fork: bool) -> None:
        """The agent's session can, or no longer can, be forked at ``id``:
        here, when it is first named."""
        ...

    async def ask(self, call_id: str, args: Mapping[str, object], *, kelpye_tool: bool) -> PermissionOutcome:
        """Decide whether the agent may make its tool call ``call_id``
        (reported through ``tool`` first) with ``args``."""
        ...


class BackendSession(ABC):
    acp_session: str

    @abstractmethod
    async def prompt(self, parts: Sequence[Part], meta: Mapping[str, str]) -> StopReason:
        """Run one turn. Raises ConnectionError when the agent goes away."""

    @abstractmethod
    async def steer(self, parts: Sequence[Part]) -> bool:
        """Add to the running turn; False when the agent can't, or runs none."""

    @abstractmethod
    async def cancel(self) -> None: ...

    @abstractmethod
    async def set_option(self, option: str, value: str | bool) -> None: ...

    @abstractmethod
    async def close(self) -> None:
        """Let the agent free what it holds for the session, which can be reopened."""

    @abstractmethod
    def detach(self) -> None:
        """Stop sending this session's updates to its sink."""


class BackendConnection(ABC):
    """One running agent. ``pid`` is its local process id, None on a remote Host."""

    pid: int | None
    capabilities: Capabilities
    can_load: bool
    can_resume: bool
    can_list: bool
    can_delete: bool

    @abstractmethod
    async def new(self, cwd: PurePosixPath, mcp: Sequence[BridgeServer], sink: BackendSink) -> BackendSession:
        """A new session. Raises LaunchRefused (``AUTH_REQUIRED``, ``PROTOCOL``)."""

    @abstractmethod
    async def reopen(self, acp_session: str, cwd: PurePosixPath, mcp: Sequence[BridgeServer], sink: BackendSink,
                     *, replay: bool) -> BackendSession:
        """An existing session; with ``replay`` its history goes to ``sink``
        first, else none of it does. Raises LaunchRefused, RuntimeError when
        the agent can't reopen sessions."""

    @abstractmethod
    async def fork(self, at: ForkPoint, cwd: PurePosixPath, mcp: Sequence[BridgeServer],
                   sink: BackendSink) -> BackendSession:
        """A new session continuing from ``at``. Raises LaunchRefused."""

    @abstractmethod
    async def list(self, cwd: PurePosixPath, cursor: str | None) -> RemotePage: ...

    @abstractmethod
    async def delete(self, acp_session: str) -> None: ...

    @abstractmethod
    async def closed(self) -> str:
        """Wait until the agent has gone; why."""

    @abstractmethod
    async def close(self) -> None:
        """Stop the agent and everything it started."""
