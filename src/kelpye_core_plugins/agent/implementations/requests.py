"""``agent-describe-requests`` and ``agent-ask`` (``agent/interfaces``):
Requests as JSON, read from their dataclass fields' type hints.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import math
import types
import typing
from collections.abc import Mapping
from typing import Any, ClassVar

from kelpye.interfaces.core_settings import PROVIDERS_TIMEOUT
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.provider import BufferRequest, Request
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye.interfaces.ui.client import safe_text
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.agent.implementations.tools import find_buffer, result, schema
from kelpye_core_plugins.agent.interfaces import ASK, DESCRIBE_REQUESTS, MAX_ASK_SECONDS, MAX_VALUE_CHARS

MAX_STRING = MAX_VALUE_CHARS // 4
MAX_ITEMS = 200
_OPAQUE = frozenset({"object", "Any", "typing.Any"})


class Opaque(TypeError):
    """A type that can't be written as JSON."""


_POSITION: dict[str, Json] = {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2,
                         "description": "[line, col], 1-based"}
_SCALARS: dict[type, str] = {bool: "boolean", int: "integer", float: "number", str: "string"}


def _hints(cls: type) -> dict[str, Any]:
    try:
        return typing.get_type_hints(cls)
    except Exception as e:  # a hint that doesn't resolve is as good as opaque
        raise Opaque(f"{cls.__name__}: {e}") from e


def _fields(cls: type) -> list[tuple[dataclasses.Field[Any], Any]]:
    hints = _hints(cls)
    return [(f, hints[f.name]) for f in dataclasses.fields(cls) if f.init]


def _optional(f: dataclasses.Field[Any]) -> bool:
    return f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING


def _union(hint: Any) -> tuple[Any, ...] | None:
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        return typing.get_args(hint)
    return None


def type_schema(hint: Any, seen: frozenset[type] = frozenset()) -> dict[str, Json]:
    """The JSON Schema of a value of type ``hint``; Opaque if there is none."""
    if (args := _union(hint)) is not None:
        rest = [a for a in args if a is not type(None)]
        if len(rest) != 1:
            raise Opaque(f"union {hint}")
        return type_schema(rest[0], seen)
    if hint is Position:
        return dict(_POSITION)
    if hint is Range:
        return {"type": "object", "properties": {"start": dict(_POSITION), "end": dict(_POSITION)},
                "required": ["start", "end"], "additionalProperties": False}
    if hint is Location:
        return {"type": "string", "description": "an absolute path or URI"}
    if hint is Buffer:
        return {"type": "string", "description": "a Buffer id or name; default: the target View's Buffer"}
    if isinstance(hint, type) and issubclass(hint, enum.Enum):
        values = [m.value for m in hint]
        return {"enum": values}
    if hint in _SCALARS:
        return {"type": _SCALARS[hint]}
    origin = typing.get_origin(hint)
    if origin in (tuple, frozenset):
        args = typing.get_args(hint)
        if origin is tuple and not (len(args) == 2 and args[1] is Ellipsis):
            raise Opaque(f"fixed tuple {hint}")
        out: dict[str, Json] = {"type": "array", "items": type_schema(args[0], seen)}
        if origin is frozenset:
            out["uniqueItems"] = True
        return out
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        if hint in seen:
            raise Opaque(f"recursive {hint.__name__}")
        return _object_schema(hint, seen | {hint})
    raise Opaque(f"type {hint}")


def _object_schema(cls: type, seen: frozenset[type]) -> dict[str, Json]:
    properties: dict[str, Json] = {}
    required: list[Json] = []
    for f, hint in _fields(cls):
        if hint is View or _union(hint) is not None and View in (_union(hint) or ()):
            continue  # the target View
        properties[f.name] = type_schema(hint, seen)
        if not _optional(f) and hint is not Buffer:
            required.append(f.name)
    out: dict[str, Json] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        out["required"] = required
    return out


def request_schema(cls: type[Request[Any]]) -> dict[str, Json] | None:
    """``cls``'s ``args`` schema, or None if it isn't offered: it acts, isn't
    ``asked_by_agents``, or has a field that can't be JSON (``object``, ``Any``,
    callables)."""
    if cls.acts or not cls.asked_by_agents:
        return None
    try:
        return _object_schema(cls, frozenset({cls}))
    except Opaque:
        return None


# --- decoding -------------------------------------------------------------------------


class Decoder:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx

    def request(self, cls: type[Request[Any]], args: Mapping[str, Any]) -> Request[Any]:
        return cls(**self._object(cls, args, "args"))

    def _object(self, cls: type, value: Any, path: str) -> dict[str, Any]:
        if not isinstance(value, Mapping):
            raise ValueError(f"{path} must be an object")  # noqa: TRY004 (the tool's error result)
        fields = _fields(cls)
        known = {f.name for f, _ in fields}
        for k in value:
            if k not in known:
                raise ValueError(f"{path}.{str(k)[:40]} is not a field of {cls.__name__}")
        out: dict[str, Any] = {}
        for f, hint in fields:
            if hint is View or (_union(hint) is not None and View in (_union(hint) or ())):
                out[f.name] = self.ctx.view
            elif f.name in value:
                out[f.name] = self.value(hint, value[f.name], f"{path}.{f.name}")
            elif hint is Buffer:
                if self.ctx.view is None:
                    raise ValueError(f"{path}.{f.name} is required: there is no target View")
                out[f.name] = self.ctx.view.buffer
            elif not _optional(f):
                raise ValueError(f"{path}.{f.name} is required")
        return out

    def value(self, hint: Any, value: Any, path: str) -> Any:
        if (args := _union(hint)) is not None:
            rest = [a for a in args if a is not type(None)]
            return self.value(rest[0], value, path)
        if hint is Position:
            return self._position(value, path)
        if hint is Range:
            if not isinstance(value, Mapping) or set(value) != {"start", "end"}:
                raise ValueError(f"{path} must be {{start, end}}")
            start, end = self._position(value["start"], f"{path}.start"), self._position(value["end"], f"{path}.end")
            if end < start:
                raise ValueError(f"{path} ends before it starts")
            return Range(start, end)
        if hint is Location:
            return Location.parse(self._typed(value, str, path))
        if hint is Buffer:
            return find_buffer(self.ctx.api, self._typed(value, str, path))
        if isinstance(hint, type) and issubclass(hint, enum.Enum):
            try:
                return hint(value)
            except ValueError:
                raise ValueError(f"{path} must be one of {[m.value for m in hint]}") from None
        if hint in _SCALARS:
            if hint is float and isinstance(value, int) and not isinstance(value, bool):
                return float(value)
            return self._typed(value, hint, path)
        origin = typing.get_origin(hint)
        if origin in (tuple, frozenset):
            if not isinstance(value, list):
                raise ValueError(f"{path} must be an array")
            item = typing.get_args(hint)[0]
            return origin(self.value(item, v, f"{path}[{i}]") for i, v in enumerate(value))
        if isinstance(hint, type) and dataclasses.is_dataclass(hint):
            return hint(**self._object(hint, value, path))
        raise ValueError(f"{path} can't be given")

    @staticmethod
    def _typed(value: Any, kind: type, path: str) -> Any:
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise ValueError(f"{path} must be a {_SCALARS.get(kind, kind.__name__)}")
        return value

    def _position(self, value: Any, path: str) -> Position:
        if not (isinstance(value, list) and len(value) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in value)):
            raise ValueError(f"{path} must be [line, col], each at least 1")
        return Position(value[0] - 1, value[1] - 1)


# --- encoding -------------------------------------------------------------------------


def encode(value: Any) -> Json:
    """An answer as JSON: display text made safe and cut, long arrays cut,
    opaque fields left out."""
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, enum.Enum):
        return encode(value.value)
    if isinstance(value, str):
        text = safe_text(value)
        return text if len(text) <= MAX_STRING else text[: MAX_STRING - 3] + "..."
    if isinstance(value, Position):
        return [value.line + 1, value.col + 1]
    if isinstance(value, Range):
        return {"start": encode(value.start), "end": encode(value.end)}
    if isinstance(value, Location):
        return safe_text(value.uri())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: encode(getattr(value, f.name)) for f in dataclasses.fields(value)
                if str(f.type) not in _OPAQUE and f.type is not object}
    if isinstance(value, tuple | list | frozenset | set):
        items = list(value)[:MAX_ITEMS]
        return [encode(v) for v in items]
    if isinstance(value, Mapping):
        return {safe_text(str(k)): encode(v) for k, v in list(value.items())[:MAX_ITEMS]}
    return safe_text(repr(value))[:MAX_STRING]


def bounded(value: Json) -> Json:
    """``value``, or its JSON cut to ``MAX_VALUE_CHARS`` as a string."""
    text = json.dumps(value)
    if len(text) <= MAX_VALUE_CHARS:
        return value
    return {"truncated": True, "json": text[: MAX_VALUE_CHARS - 3] + "..."}


# --- the tools ------------------------------------------------------------------------


def askable(ctx: ToolContext, name: str | None = None) -> list[tuple[type[Request[Any]], dict[str, Json]]]:
    out: dict[str, tuple[type[Request[Any]], dict[str, Json]]] = {}
    for cls in ctx.api.request_types(name):
        s = request_schema(cls)
        if s is not None:
            out[cls.name] = (cls, s)  # the newest of a reloaded name wins
    return [out[k] for k in sorted(out)]


def doc_of(cls: type) -> str:
    return safe_text(" ".join((cls.__doc__ or "").split()))[:500] if cls.__doc__ else ""


class DescribeRequests(AgentTool):
    name: ClassVar[str] = DESCRIBE_REQUESTS
    description: ClassVar[str] = (
        "List the Requests you can ask with agent-ask: those some Provider (a language server, a linter, a "
        "plugin) answers. Returns requests: name, doc, edits (answers describe edits; asking never applies "
        "them), args (the JSON Schema of agent-ask's args for it; positions are 1-based [line, col]) and "
        "providers (name, label, rank) that would answer at the target View.")
    input_schema: ClassVar[JsonObject] = schema({"name": {"type": "string", "description": "Only this Request."}})
    read_only: ClassVar[bool] = True

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        name = args.get("name")
        found: list[Json] = []
        for cls, s in askable(ctx, name if isinstance(name, str) else None):
            infos = ctx.api.describe_providers(cls, ctx.view)
            providers: list[Json] = [{"name": i.provider.name, "label": i.provider.label, "rank": i.rank}
                                     for i in sorted(infos, key=lambda i: i.rank or 0) if i.rank is not None]
            found.append({"name": cls.name, "doc": doc_of(cls), "edits": cls.edits, "args": s,
                          "providers": providers})
        return result(ctx, {"requests": found})


class Ask(AgentTool):
    name: ClassVar[str] = ASK
    description: ClassVar[str] = (
        "Ask a Request (see agent-describe-requests) of every Provider that answers it, e.g. hover, definition, "
        "references, diagnostics, rename. Nothing is applied: an edit comes back as data. Returns answers "
        "(provider, label, rank: lower is preferred, value) and misses (provider, reason: none, timeout, error, "
        f"stale or cancelled). timeout is in seconds, at most {MAX_ASK_SECONDS:g}.")
    input_schema: ClassVar[JsonObject] = schema({
        "request": {"type": "string", "description": "The Request's name."},
        "args": {"type": "object", "additionalProperties": True,
                 "description": "Its fields, per its args schema."},
        "timeout": {"type": "number", "minimum": 0, "maximum": MAX_ASK_SECONDS},
    }, "request", "args")
    read_only: ClassVar[bool] = True

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        name = str(args["request"])
        found = askable(ctx, name)
        if not found:
            raise ValueError(f"no Request named {safe_text(name)[:60]!r} can be asked; agent-describe-requests "
                             "lists those that can")
        [(cls, _)] = found
        raw = args["args"]
        if not isinstance(raw, Mapping):
            raise ValueError("args must be an object")  # noqa: TRY004
        request = Decoder(ctx).request(cls, raw)
        timeout = args.get("timeout")
        if not isinstance(timeout, int | float):
            at = request.buffer if isinstance(request, BufferRequest) else None
            timeout = min(ctx.api.settings.get(PROVIDERS_TIMEOUT, at), MAX_ASK_SECONDS)
        view = ctx.view
        at = view if isinstance(request, BufferRequest) and view is not None and request.buffer is view.buffer else None
        with ctx.api.span("agent.ask", request=Label(cls.name)):
            asking = ctx.api.ask(request, at=at, timeout=max(float(timeout), 0.001))
            answers = await asking.collect()
            misses = dict(asking.misses)
        return result(ctx, {
            "request": cls.name,
            "answers": [{"provider": a.provider.name, "label": a.provider.label, "rank": a.rank,
                         "value": bounded(encode(a.value))} for a in answers],
            "misses": [{"provider": p.name, "reason": m.value} for p, m in misses.items()],
        })


TOOLS = (DescribeRequests, Ask)
