"""The ``agent-annotations-*`` Agent Tools. Their input schemas are the
models' (``models.tool_schema``), and arguments are validated by the models
after the core's own check. A session reaches only its own annotations and
Walkthrough (a Thread's session: its Thread's, ``Origin.key``); everything it
places is drawn under its Owner Label.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye_core_plugins.annotations.implementations.walkthrough import step_title
from kelpye_core_plugins.annotations.interfaces import (
    AGENT_ADD,
    AGENT_CLEAR,
    AGENT_LIST,
    AGENT_WALKTHROUGH,
    MAX_PER_SESSION,
    WALKTHROUGH,
)
from kelpye_core_plugins.annotations.interfaces.models import (
    MAX_PER_CALL,
    Annotation,
    WalkthroughDraft,
    describe,
    tool_schema,
)
from kelpye_core_plugins.annotations.interfaces.service import (
    Annotations,
    Origin,
    Placed,
    Resolved,
    Stale,
    WalkthroughControl,
    Walkthroughs,
    WalkthroughState,
)

_SCHEMA = ("Selectors: symbol {symbol: 'Class.method', path|buffer} and quote {exact, prefix?, suffix?, path|buffer} "
           "stay anchored as the code changes, so prefer them; range {start_line, end_line?, start_col?, end_col?, "
           "path|buffer} (1-based) for anything else; file {path}; directory {path}; terminal-command {command: an "
           "agent-terminal-history-get id, terminal?}. path is relative to the root of the Workspace of the target "
           "View's Buffer (a terminal's follows its shell's directory). label is a short single-line title, "
           "shown as the popup's heading and, in a Walkthrough, after the step's number: don't number it or "
           "repeat it in body. body is Markdown. follow_ups are questions the user may want to "
           "ask next (never commands). The full JSON Schema of a saved Walkthrough is "
           ".kelpye/walkthroughs/walkthrough.schema.json once one is saved (annotations-walkthrough-save).")


class _Args(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AddArgs(_Args):
    annotations: tuple[Annotation, ...] = Field(min_length=1, max_length=MAX_PER_CALL)


class ClearArgs(_Args):
    ids: tuple[Annotated[str, Field(min_length=1, max_length=32)], ...] | None = Field(
        None, max_length=MAX_PER_SESSION, description="Only these; default: all of yours.")
    walkthrough: bool = Field(False, description="Also end your live Walkthrough.")


def parse[M: BaseModel](model: type[M], args: JsonObject) -> M:
    try:
        return model.model_validate(dict(args))
    except ValidationError as e:
        raise ValueError(describe(e)) from None


def _root(ctx: ToolContext) -> PurePosixPath | None:
    """What paths agents see are relative to: the Current Workspace's root."""
    workspace = ctx.client.workspace if ctx.client is not None else None
    return workspace.root.path if workspace is not None else None


def row(p: Placed, root: PurePosixPath | None) -> dict[str, Json]:
    """One annotation for an agent: where it is now, 1-based."""
    selector = p.annotation.selector
    r = p.resolution
    out: dict[str, Json] = {"id": p.id, "kind": selector.kind.value}
    location = r.location if isinstance(r, Resolved) else None
    path = getattr(selector, "path", None)
    if location is not None:
        relative = root is not None and location.path.is_relative_to(root)
        out["path"] = str(location.path.relative_to(root)) if relative and root is not None else str(location.path)
    elif path is not None:
        out["path"] = path
    else:
        out["buffer"] = getattr(selector, "buffer", None) or getattr(selector, "terminal", None)
    if r.range is not None:
        out["start"] = [r.range.start.line + 1, r.range.start.col + 1]
        out["end"] = [r.range.end.line + 1, r.range.end.col + 1]
    if p.annotation.label is not None:
        out["label"] = p.annotation.label
    if isinstance(r, Stale):
        out["stale"] = {"reason": r.reason.value, "detail": r.detail}
    if p.walkthrough is not None:
        out["walkthrough"], out["step"] = p.walkthrough, p.step
    return out


def walkthrough_row(state: WalkthroughState, me: str, root: PurePosixPath | None) -> dict[str, Json]:
    return {
        "id": state.id, "title": state.walkthrough.title, "origin": state.origin.label,
        "yours": state.origin.key == me, "current": state.current, "steps": len(state.steps),
        **({"step_rows": [row(p, root) for p in state.steps]} if state.origin.key == me else {}),
    }


def live(ctx: ToolContext) -> WalkthroughState | None:
    try:
        return ctx.api.service(WalkthroughControl, at=ctx.view if ctx.view is not None else WALKTHROUGH).state
    except ServiceUnavailable:
        return None


class AddTool(AgentTool):
    name: ClassVar[str] = AGENT_ADD
    description: ClassVar[str] = (
        "Anchor Markdown notes (annotations) on code, files, directories or terminal output, drawn in the "
        "user's editor under your label; the user sees each in a popup when the cursor reaches it. All or "
        f"nothing: one failing item places none, and the error lists every failing index and why. At most "
        f"{MAX_PER_CALL} per call and {MAX_PER_SESSION} live per session. Returns annotations: [{{id, kind, "
        "path or buffer, start: [line, col], end: [line, col], stale?}}], 1-based. " + _SCHEMA)
    input_schema: ClassVar[JsonObject] = tool_schema(AddArgs)
    consequence: ClassVar[str] = "Draw notes on code in your editor"

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        items = parse(AddArgs, args).annotations
        placed = await ctx.api.service(Annotations).add(Origin.of_tool_call(ctx), items, view=ctx.view)
        root = _root(ctx)
        return ToolResult.json({"annotations": [row(p, root) for p in placed]})


class ClearTool(AgentTool):
    name: ClassVar[str] = AGENT_CLEAR
    description: ClassVar[str] = (
        "Remove your own annotations: those in ids, else all of them; with walkthrough, also end your live "
        "Walkthrough. Returns removed (ids) and unknown (ids that aren't yours or are gone).")
    input_schema: ClassVar[JsonObject] = tool_schema(ClearArgs)
    consequence: ClassVar[str] = "Remove your notes from the editor"

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        parsed = parse(ClearArgs, args)
        me = Origin.of_tool_call(ctx).key
        removed = ctx.api.service(Annotations).remove(me, parsed.ids)
        unknown: list[Json] = [i for i in parsed.ids or () if i not in removed]
        ended = None
        if parsed.walkthrough and (state := live(ctx)) is not None and state.origin.key == me:
            ctx.api.service(WalkthroughControl, at=WALKTHROUGH).quit()
            ended = state.id
        return ToolResult.json({"removed": [*removed], "unknown": unknown, "walkthrough_ended": ended})


class ListTool(AgentTool):
    name: ClassVar[str] = AGENT_LIST
    description: ClassVar[str] = (
        "Your annotations as they are now (ranges follow the user's edits; stale ones say why), and the live "
        "Walkthrough, if any: id, title, origin, yours, current step, steps, and its step rows when it is yours.")
    read_only: ClassVar[bool] = True

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        me, root = Origin.of_tool_call(ctx).key, _root(ctx)
        mine = ctx.api.service(Annotations).placed(key=me)
        state = live(ctx)
        return ToolResult.json({
            "annotations": [row(p, root) for p in mine if p.walkthrough is None],
            "walkthrough": walkthrough_row(state, me, root) if state is not None else None,
        })


class WalkthroughTool(AgentTool):
    name: ClassVar[str] = AGENT_WALKTHROUGH
    description: ClassVar[str] = (
        "Start a guided Walkthrough: ordered annotations (steps) the user steps through with an outline beside "
        "the code; step 1 is shown at once. Every step must resolve, or none starts. Your live Walkthrough is "
        "replaced; another session's only if the user says yes (no: an error). Returns walkthrough (its id), "
        "outline and steps as agent-annotations-add returns them. " + _SCHEMA)
    input_schema: ClassVar[JsonObject] = tool_schema(WalkthroughDraft)
    consequence: ClassVar[str] = "Start a guided walkthrough of the code"

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        draft = parse(WalkthroughDraft, args)
        state = await ctx.api.service(Walkthroughs).start(Origin.of_tool_call(ctx), draft, client=ctx.client,
                                                          view=ctx.view)
        root = _root(ctx)
        outline: list[Json] = [f"{p.step}. {step_title(p.annotation)}" for p in state.steps]
        return ToolResult.json({"walkthrough": state.id, "outline": outline,
                                "steps": [row(p, root) for p in state.steps], "current": state.current})


TOOLS: tuple[type[AgentTool], ...] = (AddTool, ClearTool, ListTool, WalkthroughTool)
