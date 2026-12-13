"""Implements ``plugins.agent.command_schema`` from the same parameter
classification command runs use (``runtime.command.command_params``)."""

from __future__ import annotations

from pye.interfaces.runtime.command import CommandSpec, command_params
from pye.interfaces.ui.agent import Json, JsonObject

_TYPES: dict[type, str] = {str: "string", int: "integer", bool: "boolean"}


def command_schema(spec: CommandSpec) -> JsonObject:
    try:
        params = command_params(spec.fn)
    except Exception:  # noqa: BLE001 - never raises: an unreadable function takes no arguments
        params = ()
    properties: dict[str, Json] = {}
    required: list[Json] = []
    for p in params:
        kind = _TYPES.get(p.scalar) if p.scalar is not None else None
        if kind is None or not p.keyword or p.inject is not None or (p.ask is not None and p.ask.secret):
            continue
        properties[p.name] = {"type": kind}
        if not p.optional:
            required.append(p.name)
    schema: dict[str, Json] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema
