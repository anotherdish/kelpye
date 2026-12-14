"""Implements ``plugins.agent.command_schema`` from the parameters command
runs fill (``CommandSpec.params``)."""

from __future__ import annotations

from kelpye.interfaces.runtime.command import CommandSpec
from kelpye.interfaces.ui.agent import Json, JsonObject

_TYPES: dict[type, str] = {str: "string", int: "integer", bool: "boolean"}


def command_schema(spec: CommandSpec) -> JsonObject:
    properties: dict[str, Json] = {}
    required: list[Json] = []
    for p in spec.params:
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
