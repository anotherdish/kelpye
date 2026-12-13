"""Implements ``plugins.agent.command_schema``."""

from __future__ import annotations

import inspect
import types
import typing
from collections.abc import Callable
from typing import Annotated, Any

from pye.interfaces.runtime.command import Ask, CommandContext, CommandSpec, PendingArg
from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.agent import Json, JsonObject
from pye.interfaces.ui.view import View

_TYPES: dict[Any, str] = {str: "string", int: "integer", bool: "boolean"}
_INJECTED = (CommandContext, View, Buffer)
_BY_NAME = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def command_schema(spec: CommandSpec) -> JsonObject:
    properties: dict[str, Json] = {}
    required: list[Json] = []
    for name, kind, optional in _parameters(spec.fn):
        properties[name] = {"type": kind}
        if not optional:
            required.append(name)
    schema: dict[str, Json] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


def _parameters(fn: Callable[..., Any]) -> list[tuple[str, str, bool]]:
    """Each expressible parameter's name, JSON type and whether it may be left out."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return []
    try:
        hints: dict[str, Any] | None = typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - an unresolvable annotation leaves its parameter out
        hints = None
    out = []
    for p in sig.parameters.values():
        if p.kind not in _BY_NAME:
            continue
        hint = hints.get(p.name) if hints is not None else p.annotation
        base, marks = hint, ()
        if typing.get_origin(hint) is Annotated:
            base, *rest = typing.get_args(hint)
            marks = tuple(rest)
        asks = [m for m in marks if isinstance(m, Ask)]
        if any(a.secret for a in asks) or base in _INJECTED:
            continue
        kind = _TYPES.get(_unoptional(base))
        if kind is None:
            continue
        optional = p.default is not inspect.Parameter.empty or bool(asks) or any(isinstance(m, PendingArg) for m in marks)
        out.append((p.name, kind, optional))
    return out


def _unoptional(hint: Any) -> Any:
    """``X`` for ``X | None``, else ``hint``."""
    if typing.get_origin(hint) in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(hint) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return hint
