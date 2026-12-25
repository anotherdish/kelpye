"""``/`` commands: the agent's (``Conversation.commands``) and kelpye's own
``/clear``, recognised in a message and completed as they are typed."""

from __future__ import annotations

import re

from kelpye.interfaces.runtime.agent_sessions import AgentCommand, AgentSessionInfo
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.assistant.implementations.buffer import Assistant
from kelpye_core_plugins.assistant.implementations.mentions import typist
from kelpye_core_plugins.assistant.interfaces import ASSISTANT
from kelpye_core_plugins.lang.interfaces.requests import CompletionItem, CompletionList, Completions, ItemKind

CLEAR = AgentCommand("clear", "Start a new session with this agent; this one is kept")

_NAME = re.compile(r"/([^\s/]+)(?=\s|$)")


def offered(info: AgentSessionInfo) -> tuple[AgentCommand, ...]:
    """What may be typed in ``info``'s input."""
    commands = info.need_conversation().commands
    return commands if any(c.name == CLEAR.name for c in commands) else (*commands, CLEAR)


def clears(text: str, info: AgentSessionInfo) -> bool:
    """Whether ``text`` is kelpye's own ``/clear``."""
    return text.strip() == f"/{CLEAR.name}" and CLEAR in offered(info)


def is_command(text: str, info: AgentSessionInfo) -> bool:
    """Whether ``text`` is a command for the agent. One that hasn't said what it offers may know any."""
    m = _NAME.match(text)
    commands = info.need_conversation().commands
    return m is not None and (not commands or any(c.name == m[1] for c in commands))


def register(api: PluginApi, assistant: Assistant) -> None:
    async def complete(request: Completions) -> CompletionList | None:
        """The commands, for a ``/`` typed first in the input."""
        b, at = request.buffer, request.position
        tv = assistant.of(b)
        if tv is None or tv.transcript is None or typist(api, b, at) is None:
            return None
        start = tv.transcript.input_start()
        typed = b.text.slice(Range(start, at)) if at.line == start.line and at > start else ""
        if not typed.startswith("/") or any(c.isspace() for c in typed):
            return None
        commands = offered(tv.info)
        if any(typed == f"/{c.name}" for c in commands):
            return CompletionList(())  # RET sends
        where = Range(Position(start.line, start.col), at)
        return CompletionList(tuple(
            CompletionItem(label=f"/{c.name}", edit=TextEdit(where, f"/{c.name}{' ' if c.hint else ''}"),
                           kind=ItemKind.FUNCTION, sort_text=f"{n:04}",
                           detail=" — ".join(x for x in (c.hint, c.description) if x) or None)
            for n, c in enumerate(commands)), incomplete=True)

    api.in_scope(ASSISTANT).add_provider("commands", Completions.answered_by(complete))


__all__ = ["CLEAR", "clears", "is_command", "offered", "register"]
