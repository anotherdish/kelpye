"""ACP (protocol v1, ``agent-client-protocol``) to and from kelpye's terms.

v1 reports a tool call with ``tool_call`` and patches it with
``tool_call_update``; both become one ``ToolPatch`` holding only the fields
the agent sent. Unknown kinds and statuses are already None from the SDK
(it drops invalid values) and stay unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from acp import schema

from kelpye.implementations.threads.backend import MODE_OPTION, BackendSink, ToolPatch
from kelpye.interfaces.runtime.agent_threads import (
    MAX_COMMANDS,
    Diff,
    EntryKind,
    NoticeLevel,
    OptionChoice,
    PlanItem,
    PlanPriority,
    RemoteSession,
    StopReason,
    ThreadCommand,
    ThreadOption,
    ToolContent,
    ToolKind,
    ToolLocation,
    ToolStatus,
    Usage,
)
from kelpye.interfaces.runtime.content import Capabilities, LinkPart, Part, ResourcePart, TextPart

type Block = (schema.TextContentBlock | schema.ImageContentBlock | schema.AudioContentBlock
              | schema.ResourceContentBlock | schema.EmbeddedResourceContentBlock)

type McpServer = schema.AcpMcpServer | schema.HttpMcpServer | schema.McpServerStdio | schema.SseMcpServer

_TICKS = re.compile(r"`+")
_MESSAGES = {"agent_message_chunk": EntryKind.AGENT_MESSAGE, "agent_thought_chunk": EntryKind.THOUGHT,
             "user_message_chunk": EntryKind.USER_MESSAGE}


STATE_UPDATES = (schema.AvailableCommandsUpdate, schema.UsageUpdate, schema.SessionInfoUpdate,
                 schema.CurrentModeUpdate, schema.ConfigOptionUpdate)
"""What the session is now, rather than a piece of its history."""


# --- kelpye to ACP -------------------------------------------------------------------------


def _fenced(part: ResourcePart) -> str:
    fence = "`" * max(3, max((len(m) for m in _TICKS.findall(part.text)), default=0) + 1)
    return f"{part.uri}\n{fence}\n{part.text}\n{fence}"


def blocks(parts: Sequence[Part], capabilities: Capabilities) -> list[Block]:
    """``TextPart`` as ``text``, ``LinkPart`` as ``resource_link``, and
    ``ResourcePart`` as an embedded ``resource`` where the agent takes one,
    else as fenced text."""
    out: list[Block] = []
    for part in parts:
        match part:
            case TextPart():
                out.append(schema.TextContentBlock(type="text", text=part.text))
            case LinkPart():
                out.append(schema.ResourceContentBlock(type="resource_link", uri=part.uri, name=part.name,
                                                       title=part.title, description=part.description,
                                                       size=part.size))
            case ResourcePart() if capabilities.embedded_context:
                out.append(schema.EmbeddedResourceContentBlock(
                    type="resource",
                    resource=schema.TextResourceContents(uri=part.uri, mime_type=part.mime, text=part.text),
                    annotations=schema.Annotations(priority=part.priority)))
            case ResourcePart():
                out.append(schema.TextContentBlock(type="text", text=_fenced(part)))
    return out


def mcp_server(entry: Any) -> schema.McpServerStdio:
    """A ``BridgeServer`` as ``session/new``'s stdio ``mcpServers`` entry."""
    raw = entry.to_acp()
    return schema.McpServerStdio(name=raw["name"], command=raw["command"], args=raw["args"],
                                 env=[schema.EnvVariable(name=e["name"], value=e["value"]) for e in raw["env"]])


# --- ACP to kelpye -------------------------------------------------------------------------


def block_text(block: Any) -> str:
    """A content block as transcript text; embedded resources by URI only."""
    match block:
        case schema.TextContentBlock():
            return block.text
        case schema.ResourceContentBlock():
            return f"[{block.title or block.name}]({block.uri})"
        case schema.EmbeddedResourceContentBlock():
            return f"[{block.resource.uri}]"
        case schema.ImageContentBlock():
            return "[image]"
        case schema.AudioContentBlock():
            return "[audio]"
    return ""


def _tool_content(items: Sequence[Any]) -> tuple[ToolContent, ...]:
    out: list[ToolContent] = []
    for c in items:
        match c:
            case schema.ContentToolCallContent():
                out.append(TextPart(block_text(c.content)))
            case schema.FileEditToolCallContent():
                out.append(Diff(c.path, c.old_text, c.new_text))
    return tuple(out)


def tool_patch(update: schema.ToolCallStart | schema.ToolCallProgress | schema.ToolCallUpdate) -> ToolPatch:
    """Only the fields the agent sent (and the SDK found valid)."""
    sent = update.model_fields_set
    kind = update.kind if "kind" in sent else None
    status = update.status if "status" in sent else None
    locations = update.locations if "locations" in sent else None
    content = update.content if "content" in sent else None
    return ToolPatch(
        update.tool_call_id,
        tool=ToolKind(kind) if kind is not None else None,
        title=update.title if "title" in sent and update.title is not None else None,
        status=ToolStatus(status) if status is not None else None,
        locations=tuple(ToolLocation(loc.path, loc.line) for loc in locations) if locations is not None else None,
        content=_tool_content(content) if content is not None else None,
    )


def options(modes: schema.SessionModeState | None, config: Sequence[Any] | None) -> tuple[ThreadOption, ...]:
    """Config options where the agent gives them, else its modes as ``MODE_OPTION``."""
    if config:
        out = []
        for o in config:
            if isinstance(o, schema.SessionConfigOptionBoolean):
                out.append(ThreadOption(o.id, o.name, o.current_value))
                continue
            choices: list[OptionChoice] = []
            for item in o.options:
                group = item.options if isinstance(item, schema.SessionConfigSelectGroup) else [item]
                choices += [OptionChoice(c.value, c.name) for c in group]
            out.append(ThreadOption(o.id, o.name, o.current_value, tuple(choices)))
        return tuple(out)
    if modes is not None and modes.available_modes:
        return (ThreadOption(MODE_OPTION, "Mode", modes.current_mode_id,
                             tuple(OptionChoice(m.id, m.name) for m in modes.available_modes)),)
    return ()


def commands(offered: Sequence[schema.AvailableCommand]) -> tuple[ThreadCommand, ...]:
    """The first of each name; one that can't be typed is left out."""
    out: dict[str, ThreadCommand] = {}
    for c in offered[:MAX_COMMANDS]:
        try:
            command = ThreadCommand(c.name, c.description, c.input.root.hint if c.input is not None else "")
        except ValueError:
            continue
        out.setdefault(command.name, command)
    return tuple(out.values())


def with_mode(current: Sequence[ThreadOption], mode: str) -> tuple[ThreadOption, ...]:
    return tuple(ThreadOption(o.id, o.name, mode, o.choices) if o.id == MODE_OPTION else o for o in current)


def stop_reason(value: str) -> StopReason:
    return StopReason(value)


def remote(info: schema.SessionInfo) -> RemoteSession:
    return RemoteSession(info.session_id, info.cwd, info.title, info.updated_at)


def apply(update: Any, sink: BackendSink, current: Sequence[ThreadOption]) -> tuple[ThreadOption, ...] | None:
    """Send one ``session/update`` to ``sink``; the new options, if it changed them."""
    kind = getattr(update, "session_update", None)
    match update:
        case schema.AgentMessageChunk() | schema.AgentThoughtChunk() | schema.UserMessageChunk():
            sink.message(_MESSAGES[str(kind)], block_text(update.content), update.message_id)
        case schema.ToolCallStart() | schema.ToolCallProgress():
            sink.tool(tool_patch(update))
        case schema.AgentPlanUpdate():
            sink.plan([PlanItem(e.content, e.status == "completed", PlanPriority(e.priority)) for e in update.entries])
        case schema.SessionInfoUpdate():
            if "title" in update.model_fields_set and update.title:
                sink.info(title=update.title)
        case schema.AvailableCommandsUpdate():
            sink.info(commands=commands(update.available_commands))
        case schema.UsageUpdate():
            cost = update.cost
            sink.info(usage=Usage(update.used, update.size, cost.amount if cost else None,
                                  cost.currency if cost else ""))
        case schema.SessionUpdateCursorUpdate():
            if "capabilities" in update.model_fields_set:
                sink.cursor(update.cursor_id, update.capabilities is not None and update.capabilities.fork is not None)
        case schema.CurrentModeUpdate():
            changed = with_mode(current, update.current_mode_id)
            sink.info(options=changed)
            return changed
        case schema.ConfigOptionUpdate():
            changed = options(None, update.config_options)
            sink.info(options=changed)
            return changed
        case schema.SessionUpdateNotice():
            text = update.title + (f": {update.description}" if update.description else "")
            sink.notice(NoticeLevel(update.severity), text)
    return None
