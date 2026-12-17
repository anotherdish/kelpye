"""The ``agent-python-*`` Agent Tools (``plugins/repl.py``). Each is its own
Agent Permission, left to prompt by ``ReplPlugin.agent_permissions``."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.python import Display, Evaluation, Failure, Result, Stream
from kelpye.interfaces.ui.agent import MAX_RESULT_BYTES, ImageContent, Json, JsonObject, ToolResult
from kelpye_core_plugins.repl.implementations.render import image, plain
from kelpye_core_plugins.repl.implementations.settings import config

IMAGE_SLACK = 64 * 1024
"""Room kept in MAX_RESULT_BYTES for the JSON beside the images."""


def eval_result(ev: Evaluation, max_output: int) -> tuple[dict[str, Json], list[ImageContent]]:
    """``agent-python-eval``'s JSON and images for ``ev``."""
    output: list[str] = []
    result: str | None = None
    error: Json = None
    images: list[ImageContent] = []
    for out in ev.outputs:
        if isinstance(out, Stream):
            output.append(out.text)
        elif isinstance(out, Failure):
            error = {"ename": out.ename, "evalue": out.evalue, "traceback": list(out.traceback)}
        else:
            if isinstance(out, Display):
                text = plain(out.bundle)
                output.append(text if text.endswith("\n") else text + "\n")
            elif isinstance(out, Result):
                result = plain(out.bundle)
            found = image(out.bundle)
            if found is not None:
                images.append(ImageContent(found[1], found[0]))
    text = "".join(output)
    result_cut = max(0, len(result) - max_output) if result is not None else 0
    if result is not None:
        result = result[:max_output]
    budget = MAX_RESULT_BYTES - IMAGE_SLACK - len(text[-max_output:].encode()) - len((result or "").encode())
    kept: list[ImageContent] = []
    for img in images:
        size = len(img.data) * 4 // 3 + 64  # base64 on the wire
        if size > budget:
            break
        budget -= size
        kept.append(img)
    if len(kept) < len(images):
        text += f"[{len(images) - len(kept)} image(s) left out: the result would be too large]\n"
    cut = max(0, len(text) - max_output)
    value: dict[str, Json] = {
        "number": ev.number, "status": ev.status, "output": text[cut:], "result": result, "error": error,
        "cut": cut, "result_cut": result_cut,
    }
    return value, kept


class PythonEval(AgentTool):
    name: ClassVar[str] = "agent-python-eval"
    description: ClassVar[str] = (
        "Run Python in kelpye's own process (the Python Shell, an IPython shared with the user's Console; "
        "top-level await works). The namespace has core, api (kelpye's PluginApi, acting as you), view(), "
        "buffer() and client(). Returns number (In [n]), status (ok, error, cancelled, interrupted), output: "
        "printed text and displayed values' text, cut from the front past repl.max_output characters, cut: how "
        "many characters went, result: the value's repr or null, its start kept past repl.max_output characters, "
        "result_cut: how many characters of it went, error: {ename, evalue, traceback} or null. "
        "Images displayed or returned follow as images. It shows in the user's Console.")
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {"code": {"type": "string", "description": "Python source, one or more statements."}},
        "required": ["code"],
        "additionalProperties": False,
    }

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        code = args["code"]
        assert isinstance(code, str)
        ev = await ctx.api.python.evaluate(code, view=ctx.view)
        out, images = eval_result(ev, config(ctx.api).max_output)
        return ToolResult.json(out, *images)


class PythonComplete(AgentTool):
    name: ClassVar[str] = "agent-python-complete"
    description: ClassVar[str] = (
        "Complete Python from the Python Shell's live namespace. cursor is a code point offset into code. "
        "Returns start and end, the part of code a match replaces, and matches as [text, kind] pairs.")
    input_schema: ClassVar[JsonObject] = {
        "type": "object",
        "properties": {
            "code": {"type": "string"},
            "cursor": {"type": "integer", "minimum": 0},
        },
        "required": ["code", "cursor"],
        "additionalProperties": False,
    }
    read_only: ClassVar[bool] = True
    targets: ClassVar[bool] = False

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        code, cursor = args["code"], args["cursor"]
        assert isinstance(code, str) and isinstance(cursor, int)
        found = await ctx.api.python.complete(code, cursor)
        matches: list[Json] = [[m.text, m.kind] for m in found.matches]
        return ToolResult.json({"start": found.start, "end": found.end, "matches": matches})


TOOLS: tuple[type[AgentTool], ...] = (PythonEval, PythonComplete)
