"""The bundled ``agent`` Plugin: the built-in Agent Tools (CONTEXT.md:
Agent Tool). Sessions themselves are the core's (``runtime/agent.py``).

Lines and columns are 1-based. Every result carries ``cursor``, the newest
Event Feed id. Display text (``agent-state-get``, ``agent-screen-get``) has the Wire's
text-safety rules applied (``ui/client.py``), so hidden bidi and zero-width
characters show; ``agent-buffer-read`` returns text as it is, so edits made from
it are exact.

======================  ======================================  ========================================
tool                    arguments                               result
======================  ======================================  ========================================
agent-state-get         (targets)                               clients (id, name, size, focus, layout:
                                                                main tree and docks, floats, Views with
                                                                Region, Buffer, View Types, Selections,
                                                                scroll, Embed),
                                                                active prompt (label, owner label,
                                                                answerer, input unless secret,
                                                                candidates, selected, marks), Echo Area
                                                                text, Pass-through, Buffers (id, name,
                                                                location, modified, read-only, lines),
                                                                agent sessions (without another
                                                                session's Peer)
agent-screen-get        format="text", embeds=false (targets)   the Client's newest Frame as text: each
                                                                View as a box with its id, Buffer and
                                                                geometry, cursor and Selection marks,
                                                                rows labelled by Buffer line (L40, and
                                                                L40.1 for its wrapped next row), mode
                                                                line; floats in draw order; Echo
                                                                Area. With embeds, each placed Embed's
                                                                text alternative and, for Images and
                                                                Screencasts, the image, leaving out
                                                                images (with a note) that would pass
                                                                MAX_RESULT_BYTES. "text" is the only
                                                                format for now; json and image are
                                                                planned.
agent-buffer-read       buffer (id or name), start_line?,       text, start, end, total lines, truncated
                        end_line?                               (at most 2000 lines)
agent-embed-read        embed, view?                            ``PluginApi.read_embed``: an Image; a
                                                                Page's entry HTML and file list; a
                                                                Screencast's newest frame; a Browser's
                                                                url, title, page text and screenshot
agent-commands-list     query?, unavailable=false, (targets)    the Commands available at the target
                                                                View (``Commands.unavailable``): name,
                                                                label, first doc line, keys, policy (its
                                                                Agent Permission's, for the calling
                                                                session). With unavailable, the hidden
                                                                ones too, each entry with unavailable
                                                                (null, or the rule and its provenance)
agent-command-describe  command, (targets)                      doc, input_schema (``command_schema``),
                                                                keys, provenance, permission (policy, the
                                                                deciding agent.permissions key and its
                                                                file), unavailable (null, or the rule and
                                                                its provenance at the target View)
agent-command-run       command, args?, (targets)               outcome (completed, failed, cancelled
                                                                or waiting), result as text, error,
                                                                prompt (as in agent-state-get); returns
                                                                once the run finishes or waits for the
                                                                user (``ClientContext.submit``). An
                                                                unavailable Command fails, its error
                                                                naming the rule (``CommandUnavailable``)
agent-keys-send         keys (``parse_keys`` notation),         prompt; returns once handled
                        (targets)                               (``Keyboard.feed``)
agent-events-read       since?                                  events (id, type, source, cause,
                                                                summary), dropped, cursor
agent-events-wait       since?, timeout (s, MAX_WAIT_SECONDS)   as agent-events-read; returns at the
                                                                first new record or at the timeout
agent-read-clipboard    (targets)                               text or null
agent-requests-describe name? (targets)                         requests: name, doc, edits, args (JSON
                                                                Schema), providers ranked at the View
agent-ask               request, args, timeout? (targets)       answers (provider, label, rank, value),
                                                                misses (provider, reason)
======================  ======================================  ========================================

Every tool is also its own Agent Permission (``runtime/agent_permissions.py``): a
call the session's Permissions don't allow is refused, or waits for the user.

Command schema, what ``agent-command-describe`` advertises and ``agent-command-run``
accepts:

- Injected parameters (``CommandContext``, ``View``, ``Buffer``) are left
  out; the call's ``view`` and ``client`` fill them.
- ``str``, ``int`` and ``bool`` are string, integer and boolean. An
  optional parameter left out takes its default; null isn't accepted.
- A parameter is required unless it has a default, an ``Ask`` or a
  ``PendingArg``. An ``Ask`` parameter left out is asked on the Client,
  labelled with the session's Owner Label, and the run comes back
  ``waiting``.
- ``Ask(secret=True)`` parameters, and parameters of any other type, are
  left out and refused if passed.

Requests (``runtime/provider.py``), what ``agent-requests-describe`` lists
and ``agent-ask`` asks: the Request types some Provider answers, except
those that act (``Request.acts``), aren't ``Request.asked_by_agents``, or have a field that can't be written as
JSON (``object``, ``Any``, a callable). Asking never applies an answer, so
an edit comes back as data and nothing changes. ``args`` are the Request's
fields, from their type hints:

- a ``Buffer``: a Buffer id or name, default the target View's Buffer; a
  ``View``: the target View, never passed.
- ``Position``: ``[line, col]``, 1-based; ``Range``: ``{start, end}``;
  ``Location``: a path or URI (``Location.parse``).
- enums by value; frozen dataclasses as objects; tuples and frozensets as
  arrays; a field with a default may be left out.

Answers come back the same way, display text made safe and each value cut
to ``MAX_VALUE_CHARS`` of JSON; fields of type ``object`` (a Provider's own
``data``) are left out. ``timeout`` is at most ``MAX_ASK_SECONDS``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kelpye.interfaces.ui.agent import JsonObject

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import CommandSpec

PLUGIN = "agent"
GET_STATE = "agent-state-get"
GET_SCREEN = "agent-screen-get"
READ_BUFFER = "agent-buffer-read"
READ_EMBED = "agent-embed-read"
LIST_COMMANDS = "agent-commands-list"
DESCRIBE_COMMAND = "agent-command-describe"
RUN_COMMAND = "agent-command-run"
SEND_KEYS = "agent-keys-send"
READ_EVENTS = "agent-events-read"
WAIT_EVENTS = "agent-events-wait"
READ_CLIPBOARD = "agent-read-clipboard"
DESCRIBE_REQUESTS = "agent-requests-describe"
ASK = "agent-ask"
BUILTIN_TOOLS = frozenset({
    GET_STATE, GET_SCREEN, READ_BUFFER, READ_EMBED, LIST_COMMANDS, DESCRIBE_COMMAND, RUN_COMMAND, SEND_KEYS,
    READ_EVENTS, WAIT_EVENTS, READ_CLIPBOARD, DESCRIBE_REQUESTS, ASK,
})
"""The bundled tools' names, which are also their Agent Permissions (runtime/agent_permissions.py)."""
MAX_READ_LINES = 2000
MAX_ASK_SECONDS = 10.0
MAX_VALUE_CHARS = 16 * 1024


def command_schema(spec: CommandSpec) -> JsonObject:
    """The input schema of a Command, by the rules in the module docstring.
    Never raises: a parameter that can't be expressed is left out.
    """
    from kelpye_core_plugins.agent.implementations.schema import command_schema as _command_schema

    return _command_schema(spec)


__all__ = [
    "ASK", "BUILTIN_TOOLS", "DESCRIBE_COMMAND", "DESCRIBE_REQUESTS", "GET_SCREEN", "GET_STATE", "LIST_COMMANDS",
    "MAX_ASK_SECONDS", "MAX_READ_LINES", "MAX_VALUE_CHARS", "PLUGIN", "READ_BUFFER", "READ_CLIPBOARD", "READ_EMBED",
    "READ_EVENTS", "RUN_COMMAND", "SEND_KEYS", "WAIT_EVENTS", "command_schema",
]
