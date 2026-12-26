"""The agent channel: how an Agent Session's tool calls reach the core
(CONTEXT.md: Agent Session, Agent Tool, MCP Bridge).

``proto/kelpye/v1/editor.proto`` (rpc ``Agent``) is the wire form of these
types. An Agent Session reaches the core through the same user-only socket
as Clients (``client.serve``); its connection's first message is an
``AgentHello`` instead of a ``Hello``. It isn't a Client: it has no Layout,
Frames or input loop of its own, and acts on the user's Clients through its
tools (``runtime/agent.py``).

Flow:

1. The agent host starts ``kelpye-core mcp`` (the MCP Bridge) over stdio.
2. The bridge answers MCP ``initialize`` at once, then calls
   ``connect(socket).attach_agent(AgentHello(...))``, naming itself with
   MCP ``clientInfo``.
3. The core asks the user (``Core.attach_agent``) and, once approved,
   returns an ``AgentChannel``.
4. The bridge declares ``tools.listChanged`` in ``initialize``. Until the
   user approves, ``tools/list`` is empty and ``tools/call`` returns the
   error result "waiting for approval in kelpye", since agent hosts time out
   long before ``ATTACH_SECONDS``. On approval it sends
   ``notifications/tools/list_changed``.
5. Then it serves ``tools/list`` from ``AgentChannel.tools`` and
   ``tools/call`` through ``AgentChannel.call``. ``ToolsChanged`` becomes
   ``notifications/tools/list_changed``; ``Exit``, or a refused attach,
   ends the bridge.

The bridge marks a tool for ``Audience.HARNESS`` as one the host shows no model
(``_meta.ui.visibility``). It knows no tool by name, so adding a tool changes neither the
bridge nor the proto.

An agent kelpye launched (``runtime/agent_sessions.py``) starts the bridge
with ``TOKEN_ENV`` set; the bridge takes it out of its environment and
sends it as ``AgentHello.token``, which binds the connection to that
launched session without asking (step 3). A launched session can have up
to ``MAX_CHANNELS_PER_SESSION`` bridges bound at once.

Trust:

- The socket's user-id check (``serve``) is the security boundary. The
  user's approval, or launching the agent, is consent, not authentication. ``Peer.pid`` comes from
  the kernel; the other ``Peer`` facts are read from the process table
  afterwards, and any process of this user can set its own command line,
  name and working directory.
- Everything an agent sends is untrusted. A call's arguments are checked
  against the tool's ``input_schema`` (``check_args``) before the tool sees
  them.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from kelpye.interfaces.ui.client import MAX_MESSAGE_BYTES, Exit
from kelpye.interfaces.ui.embed import IMAGE_TYPES

type Json = None | bool | int | float | str | list[Json] | tuple[Json, ...] | dict[str, Json]
type JsonObject = Mapping[str, Json]

MAX_SESSIONS = 8
"""Agent Sessions attached at once. Further attaches are refused."""
MAX_CHANNELS_PER_SESSION = 4
"""Bridges bound at once to one launched session. Further binds are refused."""
TOKEN_BYTES = 32
"""A launch token's length."""
TOKEN_ENV = "KELPYE_AGENT_TOKEN"
"""The bridge's environment variable carrying a launch token, as hex."""
MAX_ANCESTORS = 16
"""How many of the peer's ancestor processes ``Peer.ancestors`` holds."""
MAX_CALLS = 8
"""Tool calls one session runs at once, long ones such as ``agent-events-wait``
included. Later calls wait their turn."""
MAX_PENDING_CALLS = 64
"""Unfinished calls one session may have, running or waiting. More is a
protocol error."""
ATTACH_SECONDS = 120.0
"""How long an attach waits for the user's answer before it is refused."""
MAX_ARGS_BYTES = 1024 * 1024
"""One call's encoded arguments."""
MAX_RESULT_BYTES = MAX_MESSAGE_BYTES - 64 * 1024
"""One encoded ToolResult. A larger result is replaced by an error result."""
MAX_DESCRIPTION = 4096
MAX_PEER_COMMAND_BYTES = 4096
MAX_JSON_DEPTH = 32
MAX_SCHEMA_DEPTH = 8
"""How deep closed objects nest in a tool schema, the schema itself as 1."""

_TOOL_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
_AGENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}")


@dataclass(frozen=True, slots=True)
class AgentHello:
    """An agent's first message. ``protocol_version`` is
    ``client.PROTOCOL_VERSION``. ``name`` and ``version`` are self-reported
    (MCP ``clientInfo``) and shown to the user only as that. ``name``
    matches ``[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}`` so it can't hide
    characters in a prompt or an Owner Label; the bridge replaces any other
    character with ``-``. ``version`` is at most 64 printable ASCII
    characters. ``token``, exactly ``TOKEN_BYTES`` when given, binds to the
    launched session holding it instead of asking; ``name`` and ``version``
    are then ignored. Raises ValueError otherwise.
    """

    protocol_version: int
    name: str
    version: str = ""
    token: bytes | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not _AGENT_NAME.fullmatch(self.name):
            raise ValueError("an agent name is 1-32 of [A-Za-z0-9 ._-]")
        if len(self.version) > 64 or not all(" " <= c <= "~" for c in self.version):
            raise ValueError("an agent version is at most 64 printable ASCII characters")
        if self.token is not None and (not isinstance(self.token, bytes) or len(self.token) != TOKEN_BYTES):
            raise ValueError(f"a launch token is {TOKEN_BYTES} bytes")


@dataclass(frozen=True, slots=True)
class Peer:
    """What the core found out about the connecting process (the bridge):
    ``pid`` from SO_PEERCRED (LOCAL_PEERPID on macOS), the rest from the
    process table. A field is None or empty where the platform can't tell.
    ``parent_command`` is cut to ``MAX_PEER_COMMAND_BYTES``. Informative
    only (see the module docstring), except ``ancestors``, which a launch
    token's bind checks: the parent, its parent and so on, at most
    ``MAX_ANCESTORS``; None where the platform has no process ancestry
    (macOS), empty where it couldn't be read.
    """

    pid: int
    cwd: str | None = None
    parent_pid: int | None = None
    parent_command: tuple[str, ...] = ()  # the agent host's argv
    ancestors: tuple[int, ...] | None = None


class Audience(StrEnum):
    """Who calls a tool."""

    MODEL = "model"
    HARNESS = "harness"
    """What an adapter runs inside a harness (``runtime/harness.py``). The model
    isn't told of it, and only a session with such an adapter can call it."""


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One Agent Tool as advertised. ``name`` matches ``[a-z][a-z0-9-]{0,63}`` (the AgentTool's name);
    ``input_schema`` passes ``check_schema``. ``read_only`` means the tool
    changes nothing in the Runtime (MCP ``readOnlyHint``). Raises
    ValueError otherwise.
    """

    name: str
    description: str
    input_schema: JsonObject
    read_only: bool = False
    audience: Audience = Audience.MODEL

    def __post_init__(self) -> None:
        if not _TOOL_NAME.fullmatch(self.name):
            raise ValueError(f"invalid tool name: {self.name!r:.70}")
        if len(self.description) > MAX_DESCRIPTION:
            raise ValueError("tool description too long")
        check_schema(self.input_schema)


def check_schema(schema: JsonObject) -> JsonObject:
    """Return ``schema`` if it uses only the JSON Schema subset the core
    validates, else raise ValueError.

    The top level is a closed object: ``{"type": "object", "properties":
    {...}, "required": [...], "additionalProperties": false}``, where
    ``required`` names only declared properties. A property schema is one
    of:

    - a value: ``type`` string, integer, number, boolean or array, or a list
      of one of them and "null"; with ``description`` and ``enum``;
      ``const``, ``minLength`` and ``maxLength`` on a string; ``minimum``
      and ``maximum`` on an integer or number; ``items``, ``minItems`` and
      ``maxItems`` on an array. ``items`` is any property schema but an
      array or an open object; an array without it holds strings, numbers
      and booleans.
    - a closed object, as the top level plus an optional ``description``,
      nesting at most ``MAX_SCHEMA_DEPTH`` deep.
    - a tagged union: ``{"oneOf": [closed objects], "description": ...}``
      whose branches all require one property declared as a string
      ``const``, with a distinct value per branch.
    - an open object, ``{"type": "object", "additionalProperties": true}``,
      only as a top-level property: named values the tool checks itself,
      such as ``agent-command-run``'s ``args``.

    The subset keeps tool schemas small and easy for an LLM to fill, and
    keeps a JSON Schema library out of the core.
    """
    from kelpye.implementations.agent.schema import check_schema as _check_schema

    return _check_schema(schema)


def check_args(schema: JsonObject, args: JsonObject) -> JsonObject:
    """Return ``args`` if they satisfy ``schema`` (one that passed
    ``check_schema``), else raise ValueError naming the first offending
    property by its path (``a[2].b``), never its value. A tagged union's
    branch is picked by its tag; a missing or unknown tag is refused naming
    the allowed tags. A ``bool`` isn't an integer or a number; a
    float, even ``1.0``, isn't an integer; NaN and infinities are refused;
    unknown properties are refused at every depth; values nest at most ``MAX_JSON_DEPTH``
    deep, counting ``args`` itself as 1.
    """
    from kelpye.implementations.agent.schema import check_args as _check_args

    return _check_args(schema, args)


@dataclass(frozen=True, slots=True)
class TextContent:
    text: str


@dataclass(frozen=True, slots=True)
class ImageContent:
    """Raises ValueError unless ``media_type`` is in ``embed.IMAGE_TYPES``."""

    data: bytes
    media_type: str

    def __post_init__(self) -> None:
        if self.media_type not in IMAGE_TYPES:
            raise ValueError(f"unsupported image type {self.media_type!r:.40}")


type Content = TextContent | ImageContent


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What a call returns (MCP ``CallToolResult``). A structured result is
    one JSON ``TextContent`` (``ToolResult.json``), optionally followed by
    images. An ``is_error`` result carries a one-line message, never a
    traceback. ``json`` raises ValueError for NaN or an infinity.
    """

    content: tuple[Content, ...]
    is_error: bool = False

    @classmethod
    def text(cls, text: str, *, error: bool = False) -> ToolResult:
        return cls((TextContent(text),), error)

    @classmethod
    def json(cls, value: Json, *images: ImageContent) -> ToolResult:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return cls((TextContent(text), *images))


@dataclass(frozen=True, slots=True)
class ToolsChanged:
    """The whole tool list, after it changed: a Plugin registering or
    unregistering an AgentTool (including through a Reload), a
    ``<tool>.enabled`` change, or an ``agent.permissions`` change hiding or
    showing a denied tool.
    """

    tools: tuple[ToolSpec, ...]


type AgentUpdate = ToolsChanged | Exit


class AgentRefused(Exception):
    """The attach was refused. The message says why: no Agent Tool is
    enabled, no Client to ask, the Client already has an active prompt,
    another attach is already waiting for approval, ``MAX_SESSIONS``, the
    user said no, or ``ATTACH_SECONDS`` passed; for a token, that it is
    unknown or replaced, the peer isn't the launched process's descendant,
    or ``MAX_CHANNELS_PER_SESSION``.
    """


class AgentChannel(Protocol):
    """One attached Agent Session, as the Wire and the bridge see it."""

    @property
    def label(self) -> str:
        """The session's Owner Label, e.g. ``agent:claude-code#3``."""
        ...

    def tools(self) -> Sequence[ToolSpec]:
        """The enabled tools, in registration order. Through ``connect`` it
        is as of the latest ``ToolsChanged`` received.
        """
        ...

    async def call(self, tool: str, args: JsonObject) -> ToolResult:
        """Run one tool call as this session. These come back as
        ``is_error`` results, never as raises: an unknown or disabled tool,
        arguments that aren't a JSON object, are over ``MAX_ARGS_BYTES`` or
        fail ``check_args``, a refusal, an exception from the tool, and a
        result over ``MAX_RESULT_BYTES``.

        At most ``MAX_CALLS`` run at once; the rest wait. Cancelling the
        call cancels the tool's work, except a Command run it submitted as
        input, which keeps running as any input does. Raises RuntimeError
        once the channel has closed.
        """
        ...

    def updates(self) -> AsyncIterator[AgentUpdate]:
        """``ToolsChanged`` as the tool list changes, then one ``Exit`` when
        the session ends other than by ``close``: the user stopped it
        (``session-stop``), its agent couldn't be started, or the core is shutting down. Then the iterator
        ends. A Reload doesn't end a session. Iterate it once.
        """
        ...

    async def close(self) -> None:
        """Close this channel. A session attached by asking ends with it:
        its sub-owner closes, removing everything it registered or created,
        and ``AgentDetached`` is published. A launched session only loses
        this channel and keeps everything else. Calling it twice does nothing.
        """
        ...


__all__ = [
    "ATTACH_SECONDS", "MAX_ANCESTORS", "MAX_ARGS_BYTES", "MAX_CALLS", "MAX_CHANNELS_PER_SESSION", "MAX_DESCRIPTION",
    "MAX_JSON_DEPTH", "MAX_PEER_COMMAND_BYTES", "MAX_PENDING_CALLS", "MAX_RESULT_BYTES", "MAX_SESSIONS", "TOKEN_BYTES",
    "TOKEN_ENV",
    "AgentChannel", "AgentHello", "AgentRefused", "AgentUpdate", "Content", "ImageContent", "Json",
    "JsonObject", "Peer", "TextContent", "ToolResult", "ToolSpec", "ToolsChanged", "check_args", "check_schema",
]
