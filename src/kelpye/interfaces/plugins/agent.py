"""The bundled ``agent`` Plugin: the built-in Agent Tools (CONTEXT.md:
Agent Tool). Sessions themselves are the core's (``runtime/agent.py``).

Lines and columns are 1-based. Every result carries ``cursor``, the newest
Event Feed id. Display text (``agent-get-state``, ``agent-get-screen``) has the Wire's
text-safety rules applied (``ui/client.py``), so hidden bidi and zero-width
characters show; ``agent-read-buffer`` returns text as it is, so edits made from
it are exact.

======================  ======================================  ========================================
tool                    arguments                               result
======================  ======================================  ========================================
agent-get-state         (targets)                               clients (id, name, size, focus, layout
                                                                tree, floats, Views with Buffer, Key
                                                                State, Selections, scroll, Embed),
                                                                active prompt (label, owner label,
                                                                answerer, input unless secret,
                                                                candidates, selected, marks), Echo Area
                                                                text, Pass-through, Buffers (id, name,
                                                                location, modified, read-only, lines),
                                                                agent sessions (without another
                                                                session's Peer)
agent-get-screen        format="text", embeds=false (targets)   the Client's newest Frame as text: each
                                                                View as a box with its id, Buffer and
                                                                geometry, cursor and Selection marks,
                                                                mode line; floats in draw order; Echo
                                                                Area. With embeds, each placed Embed's
                                                                text alternative and, for Images and
                                                                Screencasts, the image, leaving out
                                                                images (with a note) that would pass
                                                                MAX_RESULT_BYTES. "text" is the only
                                                                format for now; json and image are
                                                                planned.
agent-read-buffer       buffer (id or name), start_line?,       text, start, end, total lines, truncated
                        end_line?                               (at most 2000 lines)
agent-read-embed        embed, view?                            ``PluginApi.read_embed``: an Image; a
                                                                Page's entry HTML and file list; a
                                                                Screencast's newest frame; a Browser's
                                                                url, title, page text and screenshot
agent-list-commands     query?                                  name, label, first doc line, keys,
                                                                policy (its Agent Scope's, for the
                                                                calling session)
agent-describe-command  command                                 doc, input_schema (``command_schema``),
                                                                keys, provenance, scope (policy, the
                                                                deciding agent.scopes key and its file)
agent-run-command       command, args?, (targets)               outcome (completed, failed, cancelled
                                                                or waiting), result as text, error,
                                                                prompt (as in agent-get-state); returns
                                                                once the run finishes or waits for the
                                                                user (``ClientContext.submit``)
agent-send-keys         keys (``parse_keys`` notation),         prompt; returns once handled
                        (targets)                               (``Keyboard.feed``)
agent-read-events       since?                                  events (id, type, source, cause,
                                                                summary), dropped, cursor
agent-wait-events       since?, timeout (s, MAX_WAIT_SECONDS)   as agent-read-events; returns at the
                                                                first new record or at the timeout
agent-read-clipboard    (targets)                               text or null
======================  ======================================  ========================================

Every tool is also its own Agent Scope (``runtime/agent_scopes.py``): a
call the session's Scopes don't allow is refused, or waits for the user.

Command schema, what ``agent-describe-command`` advertises and ``agent-run-command``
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
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kelpye.interfaces.ui.agent import JsonObject

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.command import CommandSpec

PLUGIN = "agent"
BUILTIN_TOOLS = frozenset({
    "agent-get-state", "agent-get-screen", "agent-read-buffer", "agent-read-embed", "agent-list-commands",
    "agent-describe-command", "agent-run-command", "agent-send-keys", "agent-read-events", "agent-wait-events",
    "agent-read-clipboard",
})
"""The bundled tools' names, which are also their Agent Scopes (runtime/agent_scopes.py)."""
MAX_READ_LINES = 2000


def command_schema(spec: CommandSpec) -> JsonObject:
    """The input schema of a Command, by the rules in the module docstring.
    Never raises: a parameter that can't be expressed is left out.
    """
    from kelpye_core_plugins.agent.implementations.schema import command_schema as _command_schema

    return _command_schema(spec)


__all__ = ["BUILTIN_TOOLS", "MAX_READ_LINES", "PLUGIN", "command_schema"]
