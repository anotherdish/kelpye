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
  ``session-stop``, or the core exits). Its bridges' connections closing, or
  its process exiting or being shut down when idle (``agent.idle_seconds``),
  only unbind them; its grants, Owner Label and what it shows stay.

Threads (``AgentThreads``, ``PluginApi.agent_threads``): one ACP session
with a launched agent and its conversation, hosted by the core so it
survives a Reload. A frontend draws from ``watch``.

- A Thread is open while it has an Agent Session: from ``start``,
  ``resume`` or ``adopt`` until ``close``, ``session-stop`` or exit. Its
  agent process is started on demand, shared per Agent Server and Host,
  and may exit or be shut down when idle without closing the Thread; the
  next prompt starts it again with a new launch token and reopens the ACP
  session without replay. kelpye's own record (``agent.keep_threads``,
  ``$XDG_STATE_HOME/kelpye/threads``) is the history; it never holds what
  an LLM Context sent, only its id and titles.
- Everything an agent sends is untrusted; titles are cleaned
  (``clean_title``) when a model is built.
- The agent's own tools are asked about as the advisory ``acp-<kind>``
  Permissions (``runtime/agent_permissions.py``), each recorded as a
  ``PermissionAsk``. A call to kelpye's own tools through the MCP Bridge is
  let through there (``KELPYE_TOOL``), since kelpye checks it as an Agent
  Tool when it runs. Recognising one is heuristic, so it only saves the
  user a redundant question.
- A turn's MCP tool calls carry it (``AgentToolCalled.turn``).
"""

from __future__ import annotations

import re
import sys
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, NewType, Self

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.content import Capabilities, Mention, Part, TextPart
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV

ThreadId = NewType("ThreadId", str)
"""One Thread: an ACP session and its conversation with a launched agent."""
TurnId = NewType("TurnId", str)
"""One prompt turn of a Thread."""
EntryId = NewType("EntryId", str)
"""One entry of a Thread's conversation."""
PromptId = NewType("PromptId", str)
"""One message waiting in a Thread's queue."""

SERVER_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
"""An ``agent.servers`` key; it becomes the Owner Label ``agent:<name>#<n>``."""
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True, slots=True, repr=False)
class AgentServer:
    """How to start one Agent Server. ``argv[0]`` is a program name looked
    up on the Host's PATH, or an absolute path; in an untrusted Workspace,
    PATH inside it is skipped and a program still resolving inside it
    starts only once the user agrees (``Workspaces.ask_trust``). Revoking
    the trust of a root holding the program stops its process. ``env`` is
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
    UNTRUSTED_DECLINED = "untrusted-declined"  # its program is inside an untrusted Workspace; the user said don't
    NO_CLIENT_TO_ASK = "no-client-to-ask"  # its program is inside an untrusted Workspace, with no Client to ask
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


# --- Threads ------------------------------------------------------------------------------

MAX_TITLE = 200
"""Characters of an agent-given title kept by ``clean_title``."""


def clean_title(text: str, limit: int = MAX_TITLE) -> str:
    """Untrusted display text on one line: control, format (bidirectional
    overrides, zero-width), separator and surrogate characters dropped, runs
    of whitespace made one space, cut to ``limit`` characters."""
    kept = "".join(" " if c.isspace() else c for c in text
                   if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp"))
    line = " ".join(kept.split())
    return line if len(line) <= limit else line[: limit - 3] + "..."


class _Open(StrEnum):
    """A protocol value set that may grow: an unknown value is ``OTHER``."""

    @classmethod
    def _missing_(cls, value: object) -> Any:
        return cls.__members__.get("OTHER")


class ThreadState(StrEnum):
    STARTING = "starting"  # its agent is being launched or its session reopened
    IDLE = "idle"
    RUNNING = "running"  # a turn is in progress
    NEEDS_YOU = "needs-you"  # a turn waits for the user to answer a Permission ask
    ENDED = "ended"  # not open: no Agent Session (closed, stopped, or from an earlier run)
    FAILED = "failed"  # its launch was refused; a Notice says why


class EntryKind(StrEnum):
    USER_MESSAGE = "user-message"
    AGENT_MESSAGE = "agent-message"
    THOUGHT = "thought"
    TOOL_CALL = "tool-call"
    PLAN = "plan"
    PERMISSION = "permission"
    NOTICE = "notice"


class ToolKind(_Open):
    """ACP ``ToolKind``; its Permission is ``permission_of``."""

    READ = "read"
    EDIT = "edit"
    DELETE = "delete"
    MOVE = "move"
    SEARCH = "search"
    EXECUTE = "execute"
    THINK = "think"
    FETCH = "fetch"
    SWITCH_MODE = "switch_mode"
    OTHER = "other"


def permission_of(kind: ToolKind) -> str:
    """The ``ACP_PERMISSIONS`` name asked for ``kind``: ``acp-switch-mode`` for ``SWITCH_MODE``."""
    return "acp-" + kind.value.replace("_", "-")


class ToolStatus(_Open):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    PAUSED = "paused"  # waiting for a Permission answer
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"  # its turn was cancelled before it finished
    OTHER = "other"


class StopReason(_Open):
    END_TURN = "end_turn"
    MAX_TOKENS = "max_tokens"
    MAX_TURN_REQUESTS = "max_turn_requests"
    REFUSAL = "refusal"
    CANCELLED = "cancelled"
    ERROR = "error"  # the agent answered the prompt with an error
    DISCONNECTED = "disconnected"  # its process exited or its session ended during the turn
    OTHER = "other"


class PermissionOutcome(StrEnum):
    POLICY_ALLOWED = "policy-allowed"  # agent.permissions allows it
    ALLOWED_ONCE = "allowed-once"
    ALLOWED_SESSION = "allowed-session"  # and held for the rest of the Agent Session
    HELD = "held"  # a session grant held
    POLICY_DENIED = "policy-denied"
    REFUSED = "refused"  # the user answered no
    NOT_ASKED = "not-asked"  # refused without asking: no Client, or none free in time
    CANCELLED = "cancelled"  # its turn was cancelled, or the agent offered nothing kelpye may choose
    KELPYE_TOOL = "kelpye-tool"  # a call to kelpye's own tools, checked when it runs


class NoticeLevel(_Open):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    OTHER = "other"


class PlanPriority(_Open):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ToolLocation:
    """A file a tool call touches, as the agent reported it (untrusted)."""

    path: str
    line: int | None = None


@dataclass(frozen=True, slots=True)
class Diff:
    path: str
    old: str | None
    new: str


type ToolContent = TextPart | Diff


@dataclass(frozen=True, slots=True)
class PlanItem:
    text: str
    done: bool
    priority: PlanPriority = PlanPriority.MEDIUM


# Entry bodies: everything but UserMessage.text and the context titles comes from the agent.


@dataclass(frozen=True, slots=True)
class UserMessage:
    """What the user wrote; ``context`` is the id of the LLM Context sent
    with it, never its contents, and ``context_titles`` its Items' titles."""

    kind: ClassVar[EntryKind] = EntryKind.USER_MESSAGE
    text: str
    context: str | None = None
    context_titles: tuple[str, ...] = ()
    mentions: tuple[Mention, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentMessage:
    kind: ClassVar[EntryKind] = EntryKind.AGENT_MESSAGE
    text: str


@dataclass(frozen=True, slots=True)
class Thought:
    kind: ClassVar[EntryKind] = EntryKind.THOUGHT
    text: str


@dataclass(frozen=True, slots=True)
class ToolCall:
    """One of the agent's own tool calls, as it reports it."""

    kind: ClassVar[EntryKind] = EntryKind.TOOL_CALL
    call_id: str
    tool: ToolKind
    title: str
    status: ToolStatus
    locations: tuple[ToolLocation, ...] = ()
    content: tuple[ToolContent, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", clean_title(self.title))


@dataclass(frozen=True, slots=True)
class Plan:
    kind: ClassVar[EntryKind] = EntryKind.PLAN
    items: tuple[PlanItem, ...]


@dataclass(frozen=True, slots=True)
class PermissionAsk:
    """The agent asked to use ``permission`` (an ``acp-<kind>``) for its tool
    call ``call_id``; ``outcome`` is None while undecided."""

    kind: ClassVar[EntryKind] = EntryKind.PERMISSION
    call_id: str | None
    permission: str
    title: str
    outcome: PermissionOutcome | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", clean_title(self.title))


@dataclass(frozen=True, slots=True)
class Notice:
    """kelpye's own note about the Thread, or one the agent sent."""

    kind: ClassVar[EntryKind] = EntryKind.NOTICE
    level: NoticeLevel
    text: str


type EntryBody = UserMessage | AgentMessage | Thought | ToolCall | Plan | PermissionAsk | Notice


@dataclass(frozen=True, slots=True)
class Entry:
    """One entry of the conversation; ``turn`` is None outside a turn (a
    replayed history, a launch Notice); it then stands ``after`` a Turn, or
    at the start. ``at`` is ``time.time()`` when it was first seen."""

    id: EntryId
    turn: TurnId | None
    at: float
    body: EntryBody
    after: TurnId | None = None

    @property
    def kind(self) -> EntryKind:
        return self.body.kind


@dataclass(frozen=True, slots=True)
class ForkPoint:
    """Where the agent can start another session from: ``cursor`` in its session ``acp_session``."""

    acp_session: str
    cursor: str


TreeId = NewType("TreeId", str)
"""The files of a directory at a moment, in kelpye's checkpoint store."""


@dataclass(frozen=True, slots=True)
class FileCheckpoint:
    """The files under a Thread's root when a Turn started and ended (None:
    unknown). ``changed`` are the paths that differ, relative to that root:
    ``yours`` were also saved by someone else meanwhile, and if ``shared``,
    another Thread worked there at the same time."""

    start: TreeId
    end: TreeId | None = None
    changed: tuple[str, ...] = ()
    yours: tuple[str, ...] = ()
    shared: bool = False


@dataclass(frozen=True, slots=True)
class Turn:
    """One prompt and the agent's work on it. ``cause`` is the Event that
    submitted it; ``context`` the LLM Context id sent with it. ``parent`` is
    the Turn it followed (None: the start), so a Thread's Turns are a tree;
    it ran in the agent's session ``acp_session``, and another can continue
    from its end at ``fork``. It found the files as they were after
    ``files_from``, which differs from ``parent`` when only the conversation
    or only the files went back."""

    id: TurnId
    started: float
    ended: float | None = None
    stop: StopReason | None = None
    context: str | None = None
    cause: EventId | None = None
    parent: TurnId | None = None
    acp_session: str | None = None
    fork: ForkPoint | None = None
    files_from: TurnId | None = None
    files: FileCheckpoint | None = None


def path_to(turns: Mapping[TurnId, Turn], head: TurnId | None) -> tuple[TurnId, ...]:
    """The Turns from the start to ``head``, in order."""
    out: list[TurnId] = []
    while head is not None and head in turns and head not in out:
        out.append(head)
        head = turns[head].parent
    return tuple(reversed(out))


def on_path(entry: Entry, path: Collection[TurnId]) -> bool:
    """Whether ``entry`` is of the conversation along ``path``."""
    at = entry.turn if entry.turn is not None else entry.after
    return at is None or at in path


@dataclass(frozen=True, slots=True)
class OptionChoice:
    value: str
    name: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", clean_title(self.name))


@dataclass(frozen=True, slots=True)
class ThreadOption:
    """A setting the agent offers for its session, such as its mode or
    model. ``choices`` is empty for an on/off option."""

    id: str
    name: str
    value: str | bool
    choices: tuple[OptionChoice, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", clean_title(self.name))


MAX_COMMANDS = 500
"""Commands kept of those an agent offers."""
MAX_QUEUED = 32
"""Messages waiting in one Thread's queue."""
_COMMAND_NAME = re.compile(r"[^\s/\x00-\x1f\x7f][^\s\x00-\x1f\x7f]{0,127}")


@dataclass(frozen=True, slots=True)
class ThreadCommand:
    """A command the agent offers, sent as a message of its own: ``/name``
    and its input, which ``hint`` describes ("" when it takes none). Raises
    ValueError for a name that couldn't be typed as one."""

    name: str
    description: str = ""
    hint: str = ""

    def __post_init__(self) -> None:
        if not _COMMAND_NAME.fullmatch(self.name) or clean_title(self.name) != self.name:
            raise ValueError(f"not a command name: {self.name!r:.40}")
        object.__setattr__(self, "description", clean_title(self.description))
        object.__setattr__(self, "hint", clean_title(self.hint))


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens in the agent's context, of the ``size`` it holds (0: unknown), and what the session cost so far."""

    used: int
    size: int
    cost: float | None = None
    currency: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "currency", clean_title(self.currency, 16))


@dataclass(frozen=True, slots=True)
class Queued:
    """A message waiting for the running turn to end."""

    id: PromptId
    text: str


@dataclass(frozen=True, slots=True)
class ThreadInfo:
    """A Thread as it stands. ``session`` is its Agent Session's owner and
    ``label`` its Owner Label while open; ``acp_sessions`` are the agent's own
    sessions behind it, one per branch. ``title`` is the agent's (cleaned).
    ``turns`` counts its turns, and the conversation stands after ``head``
    (None: at the start), the files after ``files_at``; ``capabilities`` say what a prompt may carry. ``commands`` and
    ``usage`` are as the agent last reported them; ``queue`` is in sending order."""

    id: ThreadId
    server: str
    cwd: Location
    state: ThreadState
    created: float
    updated: float
    title: str | None = None
    session: str | None = None
    label: str | None = None
    acp_sessions: tuple[str, ...] = ()
    turns: int = 0
    head: TurnId | None = None
    files_at: TurnId | None = None
    can_undo_files: bool = False
    options: tuple[ThreadOption, ...] = ()
    capabilities: Capabilities = field(default_factory=Capabilities)
    commands: tuple[ThreadCommand, ...] = ()
    usage: Usage | None = None
    queue: tuple[Queued, ...] = ()

    def __post_init__(self) -> None:
        if self.title is not None:
            object.__setattr__(self, "title", clean_title(self.title))


@dataclass(frozen=True, slots=True)
class ThreadUpdate:
    """A change to one Thread, numbered ``seq`` across every Thread.
    ``entries`` and ``turns`` are those added or changed (all of them in a
    snapshot), by id; ``removed`` means it is gone."""

    seq: int
    info: ThreadInfo
    entries: tuple[Entry, ...] = ()
    turns: tuple[Turn, ...] = ()
    removed: bool = False


@dataclass(frozen=True, slots=True)
class Prompt:
    """What ``submit`` sends: ``parts`` go to the agent; ``text`` (the user's
    own words), its mentions, and the context's id and titles go in the transcript.
    ``command``: it is one of the agent's commands, which only a turn of its own can run."""

    parts: tuple[Part, ...]
    text: str
    context: str | None = None
    context_titles: tuple[str, ...] = ()
    mentions: tuple[Mention, ...] = ()
    command: bool = False

    @classmethod
    def plain(cls, text: str) -> Self:
        return cls((TextPart(text),), text)


@dataclass(frozen=True, slots=True)
class RemoteSession:
    """A session the agent keeps (ACP ``session/list``); untrusted."""

    acp_session: str
    cwd: str
    title: str | None = None
    updated: str | None = None

    def __post_init__(self) -> None:
        if self.title is not None:
            object.__setattr__(self, "title", clean_title(self.title))


@dataclass(frozen=True, slots=True)
class RemotePage:
    sessions: tuple[RemoteSession, ...]
    cursor: str | None = None


class CantGoBack(RuntimeError):
    """The conversation can't continue from there: a turn runs, or the agent
    can't fork its session there. Or the files can't be restored: no checkpoint."""


class FileAction(StrEnum):
    WRITE = "write"
    DELETE = "delete"
    MERGE = "merge"  # written with what changed since kept, as nothing overlaps
    REVIEW = "review"  # not written: for the user to merge (``FileReview``)
    LEAVE = "leave"  # not touched, for the reason given


@dataclass(frozen=True, slots=True)
class FileChange:
    location: Location
    action: FileAction
    why: str = ""


@dataclass(frozen=True, slots=True)
class FilePlan:
    """What ``restore_files`` would do to take the files to after ``to``
    (None: before the first Turn), or, with ``undo``, to before the last restore."""

    thread: ThreadId
    to: TurnId | None
    undo: bool
    changes: tuple[FileChange, ...]


@dataclass(frozen=True, slots=True)
class FileReview:
    """A file both sides changed: going from ``base`` to ``theirs`` is what was asked for."""

    location: Location
    base: str
    theirs: str


@dataclass(frozen=True, slots=True)
class Restored:
    changes: tuple[FileChange, ...]  # as done
    reviews: tuple[FileReview, ...]
    failed: tuple[tuple[Location, str], ...]  # with why; restoring again goes on with these


class QueueFull(RuntimeError):
    """``MAX_QUEUED`` messages already wait."""


class AgentThreads(ABC):
    """The core's Threads. Mutating methods but ``go`` and ``restore_files`` raise PermissionError when the
    actor is, or acts for, an Agent Session, and KeyError for an unknown
    Thread."""

    @abstractmethod
    def servers(self) -> Sequence[str]:
        """The ``agent.servers`` names, in configured order."""

    @abstractmethod
    def threads(self) -> Sequence[ThreadInfo]:
        """Open and kept Threads, most recently updated first."""

    @abstractmethod
    def get(self, id: ThreadId) -> ThreadUpdate | None:
        """One Thread with all its entries and turns (``seq`` is the latest)."""

    @abstractmethod
    async def start(self, server: str, *, cwd: Location) -> ThreadInfo:
        """A new Thread with ``server`` launched in ``cwd`` and a new ACP
        session. Raises LaunchRefused; past ``UNKNOWN_SERVER`` the Thread
        stays, ``FAILED``, with a Notice saying why."""

    @abstractmethod
    async def resume(self, id: ThreadId) -> ThreadInfo:
        """Open an ``ENDED`` or ``FAILED`` Thread again: a new Agent Session,
        and the agent reopens its session without replaying it (kelpye's
        record is the history). Raises LaunchRefused."""

    @abstractmethod
    async def submit(self, id: ThreadId, prompt: Prompt, *, cause: EventId | None, now: bool = False) -> TurnId | None:
        """Start a turn; the agent gets it once the files have a checkpoint.
        ``TurnStarted`` is published with ``cause``. Resumes a Thread that isn't open first.

        While a turn runs, ``prompt`` joins the queue (None is returned), or
        with ``now`` goes as ``send_now`` does. A turn that ends
        ``END_TURN`` sends the next one queued; after any other end the
        queue waits for ``send_now``, or for a later turn to end so. Messages
        still queued when the Agent Session ends are given up, each named in
        a Notice. Raises QueueFull, LaunchRefused."""

    @abstractmethod
    async def send_now(self, id: ThreadId, queued: PromptId | None = None) -> None:
        """Send a queued message (default: the next) without waiting: into the
        running turn where the agent takes that, else once that turn is
        cancelled. Raises KeyError when it isn't queued, LaunchRefused."""

    @abstractmethod
    def unqueue(self, id: ThreadId, queued: PromptId) -> Prompt | None:
        """Take a message out of the queue; None when it has gone."""

    @abstractmethod
    def cancel(self, id: ThreadId) -> bool:
        """Ask the agent to stop the running turn and answer its open asks
        ``CANCELLED``; False when no turn runs."""

    @abstractmethod
    def can_go(self, id: ThreadId, turn: TurnId | None) -> bool:
        """Whether the conversation can continue after ``turn`` (None: from
        the start), as far as the agent has said."""

    @abstractmethod
    def go(self, id: ThreadId, turn: TurnId | None) -> None:
        """Make ``turn`` the head: the next message follows it, on a branch of
        its own unless it ended one. Nothing is lost; the agent's session is
        reopened or forked when that message is sent. The queue is kept, held.

        Allowed to an Agent Session: the Commands calling it have Permissions
        of their own. Raises CantGoBack, KeyError for an unknown Turn."""

    @abstractmethod
    async def plan_files(self, id: ThreadId, turn: TurnId | None, *, undo: bool = False) -> FilePlan:
        """What it would take for the files to be as after ``turn``: only
        paths changed by the Turns in between, and by nobody else. With
        ``undo``, as before the last restore. Raises CantGoBack when a turn
        runs, or one in between has no checkpoint."""

    @abstractmethod
    async def restore_files(self, plan: FilePlan) -> Restored:
        """Do ``plan``, worked out again if files changed since. The files as
        they were are kept, for ``undo``. A file changed while it runs is
        left and reported ``failed``. Allowed to an Agent Session as ``go`` is."""

    @abstractmethod
    async def diff(self, id: ThreadId, turn: TurnId) -> str:
        """What changed in the files during ``turn``, as a unified diff.
        Raises CantGoBack when it has no checkpoint."""

    @abstractmethod
    async def close(self, id: ThreadId) -> None:
        """End its Agent Session (``DetachReason.THREAD_CLOSED``) and stop its
        process if no open Thread uses it. It stays listed, ``ENDED``."""

    @abstractmethod
    async def delete(self, id: ThreadId) -> None:
        """Close it, forget it and its record, and delete the agent's sessions
        where the agent offers that."""

    @abstractmethod
    async def set_option(self, id: ThreadId, option: str, value: str | bool) -> None:
        """Set one of ``ThreadInfo.options``. Raises KeyError for an unknown
        option, RuntimeError when the Thread isn't open."""

    @abstractmethod
    async def remote(self, server: str, *, cwd: Location, cursor: str | None = None) -> RemotePage:
        """One page of the sessions ``server`` keeps for ``cwd``; empty when
        it can't list them. Raises LaunchRefused."""

    @abstractmethod
    async def adopt(self, server: str, session: str, *, cwd: Location) -> ThreadInfo:
        """A new Thread for the agent's session ``session``, its history
        replayed into the entries. Raises LaunchRefused, and RuntimeError
        when the agent can't load sessions."""

    @abstractmethod
    def watch(self, since: int = 0) -> AsyncIterator[ThreadUpdate]:
        """A snapshot of each Thread changed after ``since``, then each
        change, until the caller stops. Updates a slow reader hasn't taken
        are merged per Thread, never dropped."""


__all__ = [
    "MAX_COMMANDS",
    "MAX_QUEUED",
    "MAX_TITLE",
    "SERVER_NAME",
    "AgentMessage",
    "AgentServer",
    "AgentThreads",
    "BridgeServer",
    "CantGoBack",
    "Diff",
    "Entry",
    "EntryBody",
    "EntryId",
    "EntryKind",
    "FileAction",
    "FileChange",
    "FileCheckpoint",
    "FilePlan",
    "FileReview",
    "ForkPoint",
    "LaunchRefusal",
    "LaunchRefused",
    "Notice",
    "NoticeLevel",
    "OptionChoice",
    "PermissionAsk",
    "PermissionOutcome",
    "Plan",
    "PlanItem",
    "PlanPriority",
    "Prompt",
    "PromptId",
    "QueueFull",
    "Queued",
    "RemotePage",
    "RemoteSession",
    "Restored",
    "StopReason",
    "Thought",
    "ThreadCommand",
    "ThreadId",
    "ThreadInfo",
    "ThreadOption",
    "ThreadState",
    "ThreadUpdate",
    "ToolCall",
    "ToolContent",
    "ToolKind",
    "ToolLocation",
    "ToolStatus",
    "TreeId",
    "Turn",
    "TurnId",
    "Usage",
    "UserMessage",
    "bridge_server",
    "clean_title",
    "on_path",
    "path_to",
    "permission_of",
]
