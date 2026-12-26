"""Agent Sessions (CONTEXT.md): every agent working with kelpye, live or
kept, behind ``PluginApi.agent_sessions``.

One kelpye launched has a ``Conversation`` and is kept when it stops; one that
attached from outside through the MCP Bridge has none, and is gone once it
detaches. ``Live`` is what exists only while the session does: its owner, its
label and its grants. A session that is stopped and resumed keeps its
``SessionId`` and gets a new ``Live``, so no grant or token ever comes back.

An Agent Server is a program the user names in ``agent.servers``
(``core_settings.AGENT_SERVERS``, user-only: only ``init.py`` names programs
that attach without asking). The core launches it for a session and hands it
kelpye's MCP Bridge (``bridge_server``) with a launch token, so the bridge
binds to that session without the attach prompt:

- Launching is the approval. ``agent-attach`` set to ``deny`` refuses it;
  ``allow`` and ``prompt`` launch without asking. An Agent Session can't
  launch one (``LaunchRefusal.AGENT_ACTOR``).
- It is labelled ``agent:<server>#<n>`` from the configured name,
  never from what the agent reports about itself.
- A token is 32 random bytes, replaced each time a process is started for
  the session. It grants no Agent Permission: it only replaces the attach
  prompt. Unknown or replaced tokens are refused without a prompt. On a
  local Host the bridge must descend from the session's process, where the
  platform can tell (``ui/agent.py`` ``Peer.ancestors``).
- It is live from ``start``, ``resume`` or ``adopt`` until ``stop``,
  ``session-stop`` or exit. Its bridges' connections closing, or its process
  exiting or being shut down when idle (``agent.idle_seconds``), only unbind
  them; its grants, Owner Label and what it shows stay.

Conversations are hosted by the core, so they survive a Reload. A frontend
draws from ``watch``.

- The agent process is started on demand, shared per Agent Server and Host;
  the next prompt starts it again with a new launch token and reopens the
  agent's own (ACP) session without replay. kelpye's own record
  (``agent.keep_sessions``, ``$XDG_STATE_HOME/kelpye/sessions``) is the
  history; it never holds ``Live``, nor what an LLM Context sent, only its id
  and titles.
- Everything an agent sends is untrusted; titles are cleaned
  (``clean_title``) when a model is built.
- The agent's own tools are asked about as the advisory ``acp-<kind>``
  Permissions (``runtime/agent_permissions.py``), each recorded as a
  ``PermissionAsk``. A call to kelpye's own tools through the MCP Bridge is
  let through there (``KELPYE_TOOL``), since kelpye checks it as an Agent
  Tool when it runs. Recognising one is heuristic, so it only saves the
  user a redundant question.
- A turn's MCP tool calls carry it (``AgentToolCalled.turn``).

Beside the bridge, a launched agent on the local Host is handed the MCP
servers Plugins offer (``McpOffer``) whose gates the user has turned on. The
agent runs these itself: their tools are not Agent Tools, so kelpye checks
no Agent Permission (beyond what the agent asks about on its own) and the
Agent Log doesn't show them. That is why each
needs a Setting only ``init.py`` can turn on, and says its ``consequence``.

- An agent has the servers it was given when its ACP session was last opened
  (``Conversation.mcp_servers``). Turning a gate on or off changes nothing
  for one that is running: the user is told which are ``outdated``, and
  ``restart`` brings one up to date. Until then, an agent keeps a server
  that was turned off.
- An offer that is on but can't be used never blocks a launch: a Notice in
  the conversation says why. So does one for an agent on another Host.
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, NewType, Self

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.content import Capabilities, Mention, Part, TextPart
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV, Peer

SessionId = NewType("SessionId", str)
"""One Agent Session, for as long as kelpye knows it: minted by the core, kept across stops and restarts."""
TurnId = NewType("TurnId", str)
"""One prompt turn of a conversation."""
EntryId = NewType("EntryId", str)
"""One entry of a conversation."""
PromptId = NewType("PromptId", str)
"""One message waiting in a session's queue."""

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
    UNTRUSTED_DECLINED = "untrusted-declined"  # it would run in, or from, an untrusted Workspace; the user said don't
    NO_CLIENT_TO_ASK = "no-client-to-ask"  # the same, with no Client to ask
    ATTACH_DENIED = "attach-denied"  # agent.permissions denies agent-attach
    AGENT_ACTOR = "agent-actor"  # an Agent Session asked
    NO_SDK = "no-sdk"  # the ACP client library isn't installed
    TOO_MANY_SESSIONS = "too-many-sessions"  # ui_agent.MAX_SESSIONS
    AUTH_REQUIRED = "auth-required"  # the agent needs the user to log in first
    STOPPED = "stopped"  # it was stopped while it started
    PROTOCOL = "protocol"  # the agent broke ACP or speaks an unsupported version


class LaunchRefused(Exception):
    """A launch refused for ``reason``; ``detail`` says more, never a secret."""

    def __init__(self, reason: LaunchRefusal, detail: str = "") -> None:
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True, slots=True)
class McpServer:
    """A stdio MCP server an agent is to run (ACP ``McpServerStdio``).
    ``command`` is an absolute path (no PATH lookup). A secret goes only in
    ``env``, never in ``args``, where any process could read it. Raises
    ValueError for a relative ``command`` or an invalid ``name``."""

    name: str
    command: str
    args: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}), repr=False)

    def __post_init__(self) -> None:
        if not SERVER_NAME.fullmatch(self.name):
            raise ValueError(f"invalid MCP server name {self.name!r:.40}")
        if not os.path.isabs(self.command):
            raise ValueError(f"an MCP server's command is an absolute path, not {self.command!r:.80}")

    def to_acp(self) -> dict[str, object]:
        """The ACP ``session/new`` ``mcpServers`` entry."""
        return {"name": self.name, "command": self.command, "args": list(self.args),
                "env": [{"name": k, "value": v} for k, v in self.env.items()]}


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
    ACP session opened while the gate is on; it is quick, and raises
    McpUnavailable when there is nothing to run. Raises ValueError for any
    other kind of ``gate``, an empty ``consequence``, or a ``name`` that is
    invalid or ``BRIDGE_NAME``."""

    name: str
    gate: Setting[bool]
    consequence: str
    server: Callable[[], McpServer]

    def __post_init__(self) -> None:
        if not SERVER_NAME.fullmatch(self.name) or self.name == BRIDGE_NAME:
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


# --- conversations --------------------------------------------------------------------------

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


class SessionState(StrEnum):
    STARTING = "starting"  # its agent is being launched or its session reopened
    IDLE = "idle"
    RUNNING = "running"  # a turn is in progress
    NEEDS_YOU = "needs-you"  # a turn waits for the user to answer a Permission ask
    ENDED = "ended"  # not live: stopped, or from an earlier run
    FAILED = "failed"  # its launch was refused; a Notice says why
    ATTACHED = "attached"  # from outside, so kelpye can't tell what it is doing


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
    """kelpye's own note about the session, or one the agent sent."""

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
    """The files under a session's root when a Turn started and ended (None:
    unknown). ``changed`` are the paths that differ, relative to that root:
    ``yours`` were also saved by someone else meanwhile, and if ``shared``,
    another session worked there at the same time."""

    start: TreeId
    end: TreeId | None = None
    changed: tuple[str, ...] = ()
    yours: tuple[str, ...] = ()
    shared: bool = False


@dataclass(frozen=True, slots=True)
class Turn:
    """One prompt and the agent's work on it. ``cause`` is the Event that
    submitted it; ``context`` the LLM Context id sent with it. ``parent`` is
    the Turn it followed (None: the start), so a conversation's Turns are a tree;
    it ran in the agent's own session ``acp_session``, and another can continue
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
class AgentOption:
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
"""Messages waiting in one session's queue."""
_COMMAND_NAME = re.compile(r"[^\s/\x00-\x1f\x7f][^\s\x00-\x1f\x7f]{0,127}")


@dataclass(frozen=True, slots=True)
class AgentCommand:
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
class Live:
    """What a session has only while it is live. ``owner`` is the ``source`` of
    everything it does; ``grants`` are the Permissions it holds
    (``runtime/agent_permissions.py``). Never kept, and never the same twice."""

    owner: str  # "core:agent-3"
    label: str  # "agent:claude-code#3"
    attached_at: float  # time.time()
    peer: Peer | None = None  # of one from outside, as reported
    grants: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Conversation:
    """How a launched session's conversation stands. ``acp_sessions`` are the
    agent's own sessions behind it, one per branch.
    ``turns`` counts its turns, and the conversation stands after ``head``
    (None: at the start), the files after ``files_at``; ``capabilities`` say what a prompt may carry. ``commands`` and
    ``usage`` are as the agent last reported them; ``queue`` is in sending order.
    ``mcp_servers`` names the offered MCP servers it was given and still has;
    empty while no process runs it."""

    acp_sessions: tuple[str, ...] = ()
    turns: int = 0
    head: TurnId | None = None
    files_at: TurnId | None = None
    can_undo_files: bool = False
    options: tuple[AgentOption, ...] = ()
    capabilities: Capabilities = field(default_factory=Capabilities)
    commands: tuple[AgentCommand, ...] = ()
    usage: Usage | None = None
    queue: tuple[Queued, ...] = ()
    mcp_servers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AgentSessionInfo:
    """An Agent Session as it stands. ``name`` is its ``agent.servers`` key with
    a ``conversation``, else, like ``version``, self-reported. ``directory``
    is where it works: relative paths it gives start there; it grants
    nothing. ``title`` is the agent's (cleaned). Raises ValueError with
    neither ``live`` nor ``conversation``."""

    id: SessionId
    name: str
    directory: Location
    state: SessionState
    created: float
    updated: float
    title: str | None = None
    version: str = ""
    live: Live | None = None
    conversation: Conversation | None = None

    def __post_init__(self) -> None:
        if self.live is None and self.conversation is None:
            raise ValueError("an Agent Session is live or has a conversation")
        if self.title is not None:
            object.__setattr__(self, "title", clean_title(self.title))

    @property
    def label(self) -> str:
        """Its Owner Label, or without one, while not live, its name as one."""
        return self.live.label if self.live is not None else f"agent:{self.name}"

    def need_live(self) -> Live:
        """``live``, or raise ValueError."""
        if self.live is None:
            raise ValueError(f"{self.label} isn't live")
        return self.live

    def need_conversation(self) -> Conversation:
        """``conversation``, or raise NoConversation."""
        if self.conversation is None:
            raise NoConversation(f"{self.label} attached from outside: kelpye doesn't run its conversation")
        return self.conversation


class NoConversation(ValueError):
    """The session attached from outside, so its conversation isn't kelpye's."""


@dataclass(frozen=True, slots=True)
class SessionUpdate:
    """A change to one session with a conversation, numbered ``seq`` across all.
    ``entries`` and ``turns`` are those added or changed (all of them in a
    snapshot), by id; ``removed`` means it is gone."""

    seq: int
    info: AgentSessionInfo
    entries: tuple[Entry, ...] = ()
    turns: tuple[Turn, ...] = ()
    removed: bool = False


@dataclass(frozen=True, slots=True)
class Prompt:
    """What ``submit`` sends: ``parts`` go to the agent; ``text`` (the user's
    own words), its mentions, and the context's id and titles go in the transcript.
    ``command``: it is one of the agent's commands, which only a turn of its own can run.
    ``built_for`` is the ``Live.owner`` whose grants let the
    context in: ``submit`` gives it to no other. None: it holds none."""

    parts: tuple[Part, ...]
    text: str
    context: str | None = None
    context_titles: tuple[str, ...] = ()
    mentions: tuple[Mention, ...] = ()
    command: bool = False
    built_for: str | None = None

    @classmethod
    def plain(cls, text: str) -> Self:
        return cls((TextPart(text),), text)


@dataclass(frozen=True, slots=True)
class AcpSessionInfo:
    """A session the agent keeps (ACP ``session/list``); untrusted."""

    acp_session: str
    directory: str
    title: str | None = None
    updated: str | None = None

    def __post_init__(self) -> None:
        if self.title is not None:
            object.__setattr__(self, "title", clean_title(self.title))


@dataclass(frozen=True, slots=True)
class AcpPage:
    sessions: tuple[AcpSessionInfo, ...]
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

    session: SessionId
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


class SessionBusy(RuntimeError):
    """A turn is running in ``sessions``."""

    def __init__(self, sessions: Sequence[AgentSessionInfo]) -> None:
        super().__init__(f"{', '.join(s.label for s in sessions)} still working")
        self.sessions = tuple(sessions)


class SessionChanged(RuntimeError):
    """What a Prompt was ``built_for`` is no longer live: build it again."""


class AgentSessions(ABC):
    """Every Agent Session. Methods that change one but ``go`` and
    ``restore_files`` raise PermissionError when the actor is, or acts for, an
    Agent Session, except that one may ``stop`` itself. Those about a
    conversation raise NoConversation for a session without one, and all
    raise KeyError for an unknown session.

    ``start``, ``adopt`` and ``kept_by`` run the agent in ``directory``. When
    that lies in an untrusted Workspace other than the active Client's Current
    one, they ask there first (``Workspaces.ask_trust``); declined, or with no
    Client to ask, they raise LaunchRefused and no session is made."""

    @abstractmethod
    def servers(self) -> Sequence[str]:
        """The ``agent.servers`` names, in configured order."""

    @abstractmethod
    def live(self) -> Sequence[AgentSessionInfo]:
        """The live ones, in the order they became so."""

    @abstractmethod
    def all(self) -> Sequence[AgentSessionInfo]:
        """The live and the kept, most recently updated first."""

    @abstractmethod
    def get(self, id: SessionId) -> AgentSessionInfo | None: ...

    @abstractmethod
    def of_source(self, source: str) -> AgentSessionInfo | None:
        """The live session an Event's ``source`` is, or acts within."""

    @abstractmethod
    def read(self, id: SessionId) -> SessionUpdate | None:
        """One conversation with all its entries and turns (``seq`` is the
        latest); None without one."""

    @abstractmethod
    def watch(self, since: int = 0) -> AsyncIterator[SessionUpdate]:
        """A snapshot of each conversation changed after ``since``, then each
        change, until the caller stops. Updates a slow reader hasn't taken
        are merged per session, never dropped."""

    @abstractmethod
    async def start(self, server: str, *, directory: Location) -> AgentSessionInfo:
        """A new session with ``server`` launched in ``directory`` and a new ACP
        session. Raises LaunchRefused; past ``UNKNOWN_SERVER`` and the
        question above the session stays, ``FAILED``, with a Notice saying why."""

    @abstractmethod
    async def adopt(self, server: str, acp_session: str, *, directory: Location) -> AgentSessionInfo:
        """A new session continuing the agent's own ``acp_session``, its history
        replayed into the entries. Raises LaunchRefused, and RuntimeError
        when the agent can't load sessions."""

    @abstractmethod
    async def kept_by(self, server: str, *, directory: Location, cursor: str | None = None) -> AcpPage:
        """One page of the sessions ``server`` itself keeps for ``directory``;
        empty when it can't list them. Raises LaunchRefused."""

    @abstractmethod
    async def resume(self, id: SessionId) -> AgentSessionInfo:
        """Make a stopped session live again, with a new ``Live``; the agent
        reopens its own session without replaying it (kelpye's record is the
        history). Nothing to do when it is live. Asks as ``start`` does only
        where trust was revoked since it last started. Raises LaunchRefused."""

    @abstractmethod
    async def stop(self, id: SessionId) -> None:
        """End its ``Live``. One with a conversation stays listed, ``ENDED``, and
        its process stops if no other uses it. One from outside is
        disconnected and gone; its process is its own."""

    @abstractmethod
    def outdated(self) -> Sequence[AgentSessionInfo]:
        """The live ones whose ``mcp_servers`` aren't the offers now turned on
        and available, so a ``restart`` would change what they can use."""

    @abstractmethod
    async def restart(self, id: SessionId) -> Sequence[AgentSessionInfo]:
        """Stop the agent's process and reopen the conversation with the MCP
        servers now on. Sessions sharing the process restart with it; all of
        them are returned. Each stays live and keeps its history, queue and
        grants. One never sent a message gets a new ACP session. Raises
        SessionBusy, changing nothing, while any of them runs a turn;
        ValueError when it isn't live; and LaunchRefused."""

    @abstractmethod
    async def delete(self, id: SessionId) -> None:
        """Stop it, forget it and its record, and delete the agent's own sessions
        where the agent offers that."""

    @abstractmethod
    async def submit(self, id: SessionId, prompt: Prompt, *, cause: EventId | None, now: bool = False) -> TurnId | None:
        """Start a turn; the agent gets it once the files have a checkpoint.
        ``TurnStarted`` is published with ``cause``. Resumes a session that isn't live first.

        While a turn runs, ``prompt`` joins the queue (None is returned), or
        with ``now`` goes as ``send_now`` does. A turn that ends
        ``END_TURN`` sends the next one queued; after any other end the
        queue waits for ``send_now``, or for a later turn to end so. Messages
        still queued when the session stops are given up, each named in
        a Notice. Raises SessionChanged (``Prompt.built_for``), QueueFull, LaunchRefused."""

    @abstractmethod
    async def send_now(self, id: SessionId, queued: PromptId | None = None) -> None:
        """Send a queued message (default: the next) without waiting: into the
        running turn where the agent takes that, else once that turn is
        cancelled. Raises KeyError when it isn't queued, LaunchRefused."""

    @abstractmethod
    def unqueue(self, id: SessionId, queued: PromptId) -> Prompt | None:
        """Take a message out of the queue; None when it has gone."""

    @abstractmethod
    def cancel(self, id: SessionId) -> bool:
        """Ask the agent to stop the running turn and answer its open asks
        ``CANCELLED``; False when no turn runs."""

    @abstractmethod
    def can_go(self, id: SessionId, turn: TurnId | None) -> bool:
        """Whether the conversation can continue after ``turn`` (None: from
        the start), as far as the agent has said."""

    @abstractmethod
    def go(self, id: SessionId, turn: TurnId | None) -> None:
        """Make ``turn`` the head: the next message follows it, on a branch of
        its own unless it ended one. Nothing is lost; the agent's own session is
        reopened or forked when that message is sent. The queue is kept, held.

        Allowed to an Agent Session: the Commands calling it have Permissions
        of their own. Raises CantGoBack, KeyError for an unknown Turn."""

    @abstractmethod
    async def plan_files(self, id: SessionId, turn: TurnId | None, *, undo: bool = False) -> FilePlan:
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
    async def diff(self, id: SessionId, turn: TurnId) -> str:
        """What changed in the files during ``turn``, as a unified diff.
        Raises CantGoBack when it has no checkpoint."""

    @abstractmethod
    async def set_option(self, id: SessionId, option: str, value: str | bool) -> None:
        """Set one of ``Conversation.options``. Raises KeyError for an unknown
        option, RuntimeError when the session isn't live."""


__all__ = [
    "BRIDGE_NAME",
    "MAX_COMMANDS",
    "MAX_QUEUED",
    "MAX_TITLE",
    "SERVER_NAME",
    "AcpPage",
    "AcpSessionInfo",
    "AgentCommand",
    "AgentMessage",
    "AgentOption",
    "AgentServer",
    "AgentSessionInfo",
    "AgentSessions",
    "CantGoBack",
    "Conversation",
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
    "Live",
    "McpOffer",
    "McpServer",
    "McpUnavailable",
    "NoConversation",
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
    "Restored",
    "SessionBusy",
    "SessionChanged",
    "SessionId",
    "SessionState",
    "SessionUpdate",
    "StopReason",
    "Thought",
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
