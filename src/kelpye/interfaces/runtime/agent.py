"""Agent Sessions and Agent Tools (CONTEXT.md). The core owns Agent
Sessions; Plugins provide the tools they call. The channel an agent reaches
them through is ``ui/agent.py``; the bundled tools are ``plugins/agent.py``;
the Settings are ``core_settings.AGENT_FOCUS`` and ``AGENT_FEED_SIZE``.

Attach (``Core.attach_agent``):

- The Permission ``agent-attach`` (``runtime/agent_permissions.py``) decides: ``allow``
  attaches without asking and without the facts below, ``deny`` refuses,
  ``prompt`` asks as follows.
- The core asks on the active Client with a prompt only the user's own
  typing can answer (``answerer=USER``, ``ui/prompt.py``), with the
  candidates "yes" and "no": "no" selected first; accepting doing nothing
  until one second after it appears or last changed. If that Client already has an active prompt, the attach
  is refused.
- Beside the prompt, a core-owned Floating View shows ``AgentHello.name``
  and ``version`` followed by "(self-reported)", and every ``Peer`` fact
  followed by "(reported)", each cut to 200 characters.
- One attach waits for approval at a time. If the connection closes, or
  the in-process ``attach_agent`` is cancelled, while the user is being
  asked, the prompt is withdrawn.

Sessions:

- An approved session is the core's sub-owner ``core:agent-<n>`` (``n``
  counts up for the core's life) with the Owner Label
  ``agent:<name>#<n>``. What it may do is decided by Agent Permissions
  (``runtime/agent_permissions.py``). It can't change the running Configuration
  (``ConfigurationRefused``), even through ``agent-repl-eval``, except
  for the chrome of its own Views (``ui/chrome.py``, ``AGENT_SETTINGS``): it can
  edit config files, which take effect only through ``config-reload``,
  whose ask lists the config files changed since the last load; its
  refusal is a ``PermissionDenied`` that is also a ``ConfigurationRefused``.
- The core owns the session, so it survives a Reload. Calls start only
  while no Reload is running. A call in progress when its tool's Plugin
  unloads finishes on the old code and its result is still returned. The
  tool list is looked up again afterwards and ``ToolsChanged`` is sent.
  What the session created survives too, and is listed among the Init
  Report's leftovers.
- A session acts on the user's own Clients and has none of its own. While
  one is attached, every Client, including any that attaches later, shows
  its indicator: a core-owned Floating View at the top-right corner
  labelled with the session's Owner Label. Closing it while the session
  is attached reopens it.
- The indicator also lists the Permissions the session holds for the session.
- ``session-stop`` (``STOP_COMMAND``) ends a session, chosen from those
  attached; an Agent Session may stop only itself.
- A session kelpye launched (``runtime/agent_threads.py``) attaches without
  the prompt above and is labelled with its ``agent.servers`` name. It
  outlives its connections: it ends only when closed, stopped, or at exit.
- ``session-log-show`` (``LOG_COMMAND``) opens a session's Agent Log
  ``*<label>*``, e.g. ``*agent:claude-code#3*``, asking which session only
  when there is more than one: an unlisted Buffer, read-only, owned by the core. Once shown it
  is kept after the session ends until the user closes it; a log never shown is closed when
  its session ends. An Agent Session can't close it.
  Each entry is one call's tool, arguments and result, each cut to
  ``LOG_ENTRY_BYTES``, with images written as ``[image <type> <bytes>]``
  and the call's allowed Permission checks listed; or one Agent Permission prompt or
  deny (``runtime/agent_permissions.py``).

Tools. Every tool is an ``AgentTool`` Extension class, which any Plugin can
register. The core advertises every registered one whose
``<extension name>.enabled`` is true, so a tool needs no further wiring and
goes away when its Plugin unloads, except tools whose Permission is ``deny``.
While no tool is advertised, attaches are refused. Tools are listed in
registration order. The tool name is the Extension name, verbatim:
``agent-state-get``, which is also its Permission.

Each call:

1. Its arguments are checked (``ui.agent.check_args``).
2. If the tool ``targets``, ``client`` and ``view`` are resolved.
3. Its Permission is checked (``runtime/agent_permissions.py``); a ``prompt`` waits for
   the user's answer, and a refusal is the call's error result.
4. Acting as the session, the core publishes ``AgentToolCalled`` and runs
   the tool with that Event as the Cause in effect. So every Event, edit
   and Command run it leads to has the session as ``source`` and the call
   as its Cause.
5. While profiling, the call is the Span ``agent.<tool name>`` (e.g.
   ``agent.agent-state-get``), owned by the session, with no arguments recorded.
6. It is written to the Agent Log.

Targets. When ``targets`` is set, the core adds two optional arguments:
``client`` (a ClientId; default: the Client holding ``view``, else the
active Client) and ``view`` (a ViewId; default: that Client's active View).

Agent Permissions (``runtime/agent_permissions.py``) decide what a session may do.

Redaction:

- While a secret prompt is active on a Client, no tool returns its input,
  and sending that Client input as an Agent Session (``Keyboard.feed``,
  ``ClientContext.submit``) raises PermissionError. So an agent can't
  read, edit or submit a half-typed secret.
- Keys the user typed are never exposed. The Event Feed leaves out
  ``KeyInput`` and ``KeyPending``, and holds ``CommandInvoked`` with
  ``keys`` emptied.
- The Event Feed also leaves out the session's own ``AgentToolCalled``,
  so a ``wait`` made inside a call isn't woken by that call.
- ``Ask(secret=True)`` parameters are never accepted from an agent.

``Registrar.emit`` refuses the Event classes in this module, as it does the
core's, so a Plugin can't forge an agent's attach or call.
"""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol

from kelpye.interfaces.config.settings import ReadAt
from kelpye.interfaces.runtime.command import NoClient
from kelpye.interfaces.runtime.agent_threads import StopReason, ThreadId, TurnId
from kelpye.interfaces.runtime.events import Event, EventId, EventRecord
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.ui.agent import JsonObject, Peer, ToolResult, ToolSpec
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import ClientContext
    from kelpye.interfaces.runtime.plugin import PluginApi
    from kelpye.interfaces.ui.view import View

TOOL_PREFIX = "agent-"
STOP_COMMAND = "session-stop"
LOG_COMMAND = "session-log-show"
LOG_ENTRY_BYTES = 4096
MAX_WAIT_SECONDS = 60.0

NO_ARGS: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}


@dataclass(frozen=True, slots=True)
class AgentSessionInfo:
    """One attached session. ``owner`` is the ``source`` of everything it
    does. ``name`` and ``version`` are self-reported, except for a launched
    session (``runtime/agent_threads.py``), whose ``name`` is its ``server``,
    the ``agent.servers`` key it was launched from, for its ``thread``.
    ``grants`` are the Permissions it holds for the session
    (``runtime/agent_permissions.py``).
    """

    owner: str  # "core:agent-3"
    label: str  # "agent:claude-code#3"
    name: str
    version: str
    peer: Peer | None
    attached_at: float  # time.time()
    grants: frozenset[str] = frozenset()
    thread: ThreadId | None = None
    server: str | None = None


@dataclass(frozen=True, slots=True)
class FeedPage:
    """Records after a cursor, oldest first. ``dropped`` counts records
    after it that left the Feed before they were read. ``cursor`` is the
    newest record's id, to pass as the next ``since``.
    """

    records: tuple[EventRecord[Event], ...]
    dropped: int
    cursor: EventId


class EventFeed(Protocol):
    """One session's Event Feed: up to ``agent_session.feed_size`` records
    of the Events published since it attached, oldest dropped first (see
    Redaction in the module docstring).
    """

    def read(self, since: EventId | None = None) -> FeedPage:
        """Records after ``since``; without it, every record held."""
        ...

    async def wait(self, since: EventId | None, timeout: float) -> FeedPage:
        """``read``, after waiting until there is a record after ``since``
        or ``timeout`` seconds pass, at most ``MAX_WAIT_SECONDS``. Raises
        ValueError for a negative ``timeout``.
        """
        ...


@dataclass(frozen=True, kw_only=True)
class AgentEvent(Event):
    """Scope ``GLOBAL_PATH``. ``source`` is the session's owner."""

    session: str  # AgentSessionInfo.owner


@dataclass(frozen=True, kw_only=True)
class AgentAttached(AgentEvent):
    label: str


class DetachReason(StrEnum):
    STOPPED = "stopped"  # session-stop
    DISCONNECTED = "disconnected"  # an asked-for session's connection closed, or AgentChannel.close
    EXIT = "exit"  # the core shut down
    THREAD_CLOSED = "thread-closed"  # a launched session's Thread was closed


@dataclass(frozen=True, kw_only=True)
class AgentDetached(AgentEvent):
    """The session ended; a launched session's channels closing doesn't end it."""

    reason: DetachReason


@dataclass(frozen=True, kw_only=True)
class AgentPermissionChanged(AgentEvent):
    """The user's answer to a Permission ask, or a revoke (``runtime/agent_permissions.py``).
    A session's grants ending with it publish nothing beyond
    ``AgentDetached``.
    """

    permission: str  # the Agent Permission's name; ``scope`` is the Event's
    change: Literal["no", "once", "session", "revoked"]


@dataclass(frozen=True, kw_only=True)
class AgentToolCalled(AgentEvent):
    """One tool call, the Cause of everything the call does. It carries no
    arguments, which can hold Buffer text; those are in the Agent Log.
    ``turn`` is the Thread's prompt turn the call was made in, if known.
    """

    tool: str
    client: ClientId | None = None
    view: ViewId | None = None
    turn: TurnId | None = None


@dataclass(frozen=True, kw_only=True)
class TurnStarted(AgentEvent):
    """A Thread's turn began (``runtime/agent_threads.py``); its Cause is the
    Event that submitted it. ``context`` is the LLM Context id sent with it."""

    thread: ThreadId
    turn: TurnId
    context: str | None = None


@dataclass(frozen=True, kw_only=True)
class TurnEnded(AgentEvent):
    thread: ThreadId
    turn: TurnId
    stop: StopReason


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Where a call runs. ``api`` is the registering Plugin's, and the call
    runs acting as the session, so what it does through ``api`` is the
    session's. ``client`` and ``view`` are the resolved targets: None
    without ``targets`` or when no Client is attached. ``cause`` is this
    call's ``AgentToolCalled``. ``feed`` is the session's Event Feed.
    ``turn`` is ``AgentToolCalled.turn``.
    """

    api: PluginApi
    session: AgentSessionInfo
    cause: EventId
    feed: EventFeed
    client: ClientContext | None = None
    view: View | None = None
    turn: TurnId | None = None

    def need_client(self) -> ClientContext:
        """``client``, or raise NoClient."""
        if self.client is None:
            raise NoClient("no Client is attached")
        return self.client


@dataclass(frozen=True)
class AgentToolConfig:
    """The base of every AgentTool's Config."""


class AgentTool(Extension):
    """An operation Agent Sessions can call (see the module docstring).

    - ``name`` is the Extension name, the tool name and the Permission:
      ``agent-<plugin>-<what>`` by convention (the bundled ones are
      ``agent-<what>``). A Command of the same name refuses registration.
    - ``consequence`` is its Permission's one line for the ask
      (``agent_permissions.HasPermission``); the default is the first line of
      ``description``. ``register_extension`` raises ValueError for one
      past ``MAX_CONSEQUENCE`` or with a control character.
    - ``input_schema`` follows ``ui.agent.check_schema`` and doesn't
      declare ``client`` or ``view`` while ``targets`` is set.
    - ``read_only`` is advertised to the agent host and isn't enforced.

    ``register_extension`` builds ``tool_spec(cls)`` and raises its
    ValueError: a name not starting ``agent-``, a missing or too long ``description``, a schema failing
    ``check_schema``, or a declared ``client``/``view``.
    ``PluginApi.add_rule`` with an ``ActivationRule`` for an AgentTool, and
    ``Registrar.attach`` of one, raise TypeError.

    The core builds a new instance for every call, with its Config read
    globally (``read_at = "global"``). ``call`` runs the registering Plugin's code acting as the
    session. Like a Service call it doesn't pass through Command
    Middleware; work that should be guardable belongs in a Command the tool
    runs.
    """

    description: ClassVar[str]
    input_schema: ClassVar[JsonObject] = NO_ARGS
    read_only: ClassVar[bool] = False
    targets: ClassVar[bool] = True
    consequence: ClassVar[str] = ""  # "": the first line of ``description``
    Config: ClassVar[type] = AgentToolConfig
    read_at: ClassVar[ReadAt] = "global"

    @abstractmethod
    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        """Do the call. ``args`` have passed the schema, without ``client``
        and ``view``. Raise ValueError, or a domain error, to refuse: its
        message becomes the error result.
        """
        ...

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        """Never called: Agent Tools aren't attached to Scopes."""


def tool_spec(cls: type[AgentTool]) -> ToolSpec:
    """The advertised form of ``cls``, with ``client`` and ``view`` added to
    its schema when ``targets`` is set. Raises ValueError as described for
    ``register_extension`` in ``AgentTool``.
    """
    from kelpye.implementations.agent.schema import tool_spec as _tool_spec

    return _tool_spec(cls)


__all__ = [
    "LOG_COMMAND", "LOG_ENTRY_BYTES", "MAX_WAIT_SECONDS", "NO_ARGS", "STOP_COMMAND", "TOOL_PREFIX",
    "AgentAttached", "AgentDetached", "AgentEvent", "AgentPermissionChanged", "AgentSessionInfo", "AgentTool",
    "AgentToolCalled", "AgentToolConfig", "DetachReason", "EventFeed", "FeedPage", "ToolContext", "TurnEnded",
    "TurnStarted", "tool_spec",
]
