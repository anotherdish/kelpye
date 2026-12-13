"""Agent Sessions and Agent Tools (CONTEXT.md). The core owns Agent
Sessions; Plugins provide the tools they call. The channel an agent reaches
them through is ``ui/agent.py``; the bundled tools are ``plugins/agent.py``;
the Settings are ``core_settings.AGENT_FOCUS`` and ``AGENT_FEED_SIZE``.

Attach (``Core.attach_agent``):

- The core asks on the active Client with a prompt only the user's own
  typing can answer, with the candidates "yes" and "no": "no" selected first; keys from ``Keyboard.feed`` and
  ``ClientContext.submit`` dropped; any Agent Session's change to it
  answering no; accepting doing nothing until one second after it appears
  or last changed. If that Client already has an active prompt, the attach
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
  ``agent:<name>#<n>``. It can do anything in the Runtime. It can't change
  the running Configuration (``ConfigurationRefused``): it can edit config
  files, but they take effect only through a Reload, and its
  ``reload-config`` waits for the user's approval, whose prompt lists the
  config files changed since the last load.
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
- ``agent-stop`` (``STOP_COMMAND``) ends a session, chosen from those
  attached; an Agent Session may stop only itself.
- ``show-agent-log`` (``LOG_COMMAND``) opens a session's Agent Log
  ``*<label>*``, e.g. ``*agent:claude-code#3*``, asking which session only
  when there is more than one: a listed Buffer, read-only, owned by the core, and kept after the
  session ends until the user closes it. An Agent Session can't close it.
  Each entry is one call's tool, arguments and result, each cut to
  ``LOG_ENTRY_BYTES``, with images written as ``[image <type> <bytes>]``.

Tools. Every tool is an ``AgentTool`` Extension class, which any Plugin can
register. The core advertises every registered one whose
``<extension name>.enabled`` is true, so a tool needs no further wiring and
goes away when its Plugin unloads. While no tool is enabled, attaches are
refused. Tools are listed in registration order. The tool name comes
from the Extension name (``tool_name``):
``agent-get-state`` is ``get_state``, ``agent-git-blame`` is ``git_blame``.

Each call:

1. Its arguments are checked (``ui.agent.check_args``).
2. If the tool ``targets``, ``client`` and ``view`` are resolved.
3. Acting as the session, the core publishes ``AgentToolCalled`` and runs
   the tool with that Event as the Cause in effect. So every Event, edit
   and Command run it leads to has the session as ``source`` and the call
   as its Cause.
4. While profiling, the call is the Span ``agent.<tool name>`` (e.g.
   ``agent.get_state``), owned by the session, with no arguments recorded.
5. It is written to the Agent Log.

Targets. When ``targets`` is set, the core adds two optional arguments:
``client`` (a ClientId; default: the Client holding ``view``, else the
active Client) and ``view`` (a ViewId; default: that Client's active View).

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
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol

from pye.interfaces.runtime.command import NoClient
from pye.interfaces.runtime.events import Event, EventId, EventRecord
from pye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from pye.interfaces.ui.agent import JsonObject, Peer, ToolResult, ToolSpec
from pye.interfaces.ui.client import ClientId
from pye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from pye.interfaces.runtime.command import ClientContext
    from pye.interfaces.runtime.plugin import PluginApi
    from pye.interfaces.ui.view import View

TOOL_PREFIX = "agent-"
STOP_COMMAND = "agent-stop"
LOG_COMMAND = "show-agent-log"
LOG_ENTRY_BYTES = 4096
MAX_WAIT_SECONDS = 60.0

NO_ARGS: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}


@dataclass(frozen=True, slots=True)
class AgentSessionInfo:
    """One attached session. ``owner`` is the ``source`` of everything it
    does. ``name`` and ``version`` are self-reported.
    """

    owner: str  # "core:agent-3"
    label: str  # "agent:claude-code#3"
    name: str
    version: str
    peer: Peer | None
    attached_at: float  # time.time()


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
    """Scope ``(USER, DEFAULT)``. ``source`` is the session's owner."""

    session: str  # AgentSessionInfo.owner


@dataclass(frozen=True, kw_only=True)
class AgentAttached(AgentEvent):
    label: str


@dataclass(frozen=True, kw_only=True)
class AgentDetached(AgentEvent):
    reason: Literal["stopped", "disconnected", "exit"]
    """stopped: ``agent-stop``. disconnected: the connection closed or
    ``AgentChannel.close`` was called. exit: the core shut down."""


@dataclass(frozen=True, kw_only=True)
class AgentToolCalled(AgentEvent):
    """One tool call, the Cause of everything the call does. It carries no
    arguments, which can hold Buffer text; those are in the Agent Log.
    """

    tool: str
    client: ClientId | None = None
    view: ViewId | None = None


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Where a call runs. ``api`` is the registering Plugin's, and the call
    runs acting as the session, so what it does through ``api`` is the
    session's. ``client`` and ``view`` are the resolved targets: None
    without ``targets`` or when no Client is attached. ``cause`` is this
    call's ``AgentToolCalled``. ``feed`` is the session's Event Feed.
    """

    api: PluginApi
    session: AgentSessionInfo
    cause: EventId
    feed: EventFeed
    client: ClientContext | None = None
    view: View | None = None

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

    - ``name`` is the Extension name: ``agent-<plugin>-<what>`` by
      convention (the bundled ones are ``agent-<what>``).
    - ``input_schema`` follows ``ui.agent.check_schema`` and doesn't
      declare ``client`` or ``view`` while ``targets`` is set.
    - ``read_only`` is advertised to the agent host and isn't enforced.

    ``register_extension`` builds ``tool_spec(cls)`` and raises its
    ValueError: a name not starting ``agent-`` or not giving a valid tool
    name, a missing or too long ``description``, a schema failing
    ``check_schema``, or a declared ``client``/``view``.
    ``PluginApi.add_rule`` with an ``ActivationRule`` for an AgentTool, and
    ``Registrar.attach`` of one, raise TypeError.

    The core builds a new instance for every call, with its Config resolved
    at USER Scope. ``call`` runs the registering Plugin's code acting as the
    session. Like a Service call it doesn't pass through Command
    Middleware; work that should be guardable belongs in a Command the tool
    runs.
    """

    description: ClassVar[str]
    input_schema: ClassVar[JsonObject] = NO_ARGS
    read_only: ClassVar[bool] = False
    targets: ClassVar[bool] = True
    Config: ClassVar[type] = AgentToolConfig

    @abstractmethod
    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        """Do the call. ``args`` have passed the schema, without ``client``
        and ``view``. Raise ValueError, or a domain error, to refuse: its
        message becomes the error result.
        """
        ...

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        """Never called: Agent Tools aren't attached to Scopes."""


def tool_name(cls: type[AgentTool]) -> str:
    """``get_state`` for ``agent-get-state``. One-to-one, since Extension
    names have no ``_``. Raises ValueError if the name doesn't start with
    ``agent-``.
    """
    if not cls.name.startswith(TOOL_PREFIX):
        raise ValueError(f"an AgentTool's name starts with {TOOL_PREFIX!r}: {cls.name!r}")
    return cls.name.removeprefix(TOOL_PREFIX).replace("-", "_")


def tool_spec(cls: type[AgentTool]) -> ToolSpec:
    """The advertised form of ``cls``, with ``client`` and ``view`` added to
    its schema when ``targets`` is set. Raises ValueError as described for
    ``register_extension`` in ``AgentTool``.
    """
    from pye.implementations.agent.schema import tool_spec as _tool_spec

    return _tool_spec(cls)


__all__ = [
    "LOG_COMMAND", "LOG_ENTRY_BYTES", "MAX_WAIT_SECONDS", "NO_ARGS", "STOP_COMMAND", "TOOL_PREFIX",
    "AgentAttached", "AgentDetached", "AgentEvent", "AgentSessionInfo", "AgentTool", "AgentToolCalled",
    "AgentToolConfig", "EventFeed", "FeedPage", "ToolContext", "tool_name", "tool_spec",
]
