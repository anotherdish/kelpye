"""``agent-get-llm-context``: the LLM Context for the target View, built for
and gated by the calling session, as Agent Client Protocol content blocks."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye_core_plugins.llmcontext.interfaces import AGENT_GET
from kelpye_core_plugins.llmcontext.interfaces.models import Question
from kelpye_core_plugins.llmcontext.interfaces.parts import Capabilities, Part, ResourcePart, TextPart
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder


def part_json(part: Part) -> Json:
    if isinstance(part, TextPart):
        return {"type": "text", "text": part.text}
    if isinstance(part, ResourcePart):
        return {"type": "resource", "resource": {"uri": part.uri, "mimeType": part.mime, "text": part.text},
                "annotations": {"priority": part.priority}}
    out: dict[str, Json] = {"type": "resource_link", "uri": part.uri, "name": part.name, "title": part.title}
    if part.description is not None:
        out["description"] = part.description
    if part.size is not None:
        out["size"] = part.size
    return out


class GetLLMContext(AgentTool):
    name: ClassVar[str] = AGENT_GET
    description: ClassVar[str] = (
        "The editor context the user's assistant would send with a question about the target View: the "
        "preamble, Workspace, visible lines and selections, other Views, recent Buffers, diagnostics, "
        "annotations and more, each sent in full, linked (title and URI only: your Permissions don't allow "
        "it without asking, or another session wrote it) or left out, secrets redacted, fit to max_tokens. "
        "Returns context (its id, for show-llm-context), parts (text, resource and resource_link blocks) "
        "and entries (title, uri, reason, inclusion, why, tokens).")
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {"max_tokens": {"type": "integer", "minimum": 64, "maximum": 1_000_000,
                                      "description": "A smaller budget than llmcontext.max_tokens."}},
        "additionalProperties": False,
    }
    read_only: ClassVar[bool] = True
    consequence: ClassVar[str] = "Read what is on screen and around it, as the assistant would send it"

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        if ctx.view is None:
            raise ValueError("no View to build the context for: no Client is attached")
        limit = args.get("max_tokens")
        c = await ctx.api.service(LLMContextBuilder).build(
            Question("", ctx.view, ctx.client, cause=ctx.cause), ctx.session, Capabilities(embedded_context=True),
            max_tokens=limit if isinstance(limit, int) else None)
        entries: list[Json] = [{"title": e.title, "uri": e.target.uri(), "reason": e.reason.value,
                                "inclusion": e.inclusion.value, "why": e.why.value, "tokens": e.tokens}
                               for e in c.entries]
        return ToolResult.json({"context": c.id, "parts": [part_json(p) for p in c.parts], "entries": entries})


TOOLS: tuple[type[AgentTool], ...] = (GetLLMContext,)
