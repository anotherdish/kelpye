"""Implements ``ui.agent.check_schema``, ``ui.agent.check_args`` and
``runtime.agent.tool_spec``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, TypeIs

from kelpye.interfaces.ui.agent import MAX_JSON_DEPTH, Json, JsonObject, ToolSpec

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.agent import AgentTool

_TOP_KEYS = frozenset({"type", "properties", "required", "additionalProperties"})
_PROPERTY_KEYS = frozenset(
    {"type", "description", "enum", "minimum", "maximum", "maxLength", "items", "additionalProperties"})
_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})
_SCALARS = frozenset({"string", "integer", "number", "boolean"})
_TARGETS: dict[str, Json] = {
    "client": {"type": "string", "description": "A Client id. Default: the Client holding view, else the active one."},
    "view": {"type": "string", "description": "A View id. Default: the Client's active View."},
}


def _name(name: object) -> str:
    return f"{name!r:.70}"


def _is_number(value: object) -> TypeIs[int | float]:
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, int) and not isinstance(value, bool)


def _is_list(value: object) -> TypeIs[list[Json] | tuple[Json, ...]]:
    return isinstance(value, (list, tuple))


# --- check_schema --------------------------------------------------------------------


def check_schema(schema: JsonObject) -> JsonObject:
    if not isinstance(schema, Mapping):
        raise ValueError("a tool schema is an object")
    if extra := set(schema) - _TOP_KEYS:
        raise ValueError(f"unsupported schema keywords: {sorted(map(str, extra))!r:.200}")
    if schema.get("type") != "object":
        raise ValueError('a tool schema has "type": "object"')
    if schema.get("additionalProperties") is not False:
        raise ValueError('a tool schema has "additionalProperties": false')
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        raise ValueError('a tool schema has "properties"')
    for name, prop in properties.items():
        if not isinstance(name, str):
            raise ValueError("property names are strings")
        _check_property(name, prop, nested=False)
    required = schema.get("required", [])
    if not _is_list(required):
        raise ValueError('"required" is a list')
    for name in required:
        if not isinstance(name, str) or name not in properties:
            raise ValueError(f"required property {_name(name)} isn't declared")
    return schema


def _kinds(name: str, kind: Json) -> frozenset[str]:
    """The JSON types a property takes, "null" included when declared."""
    if isinstance(kind, str) and kind in _TYPES:
        return frozenset({kind})
    if _is_list(kind):
        kinds = frozenset(k for k in kind if isinstance(k, str))
        if len(kind) == 2 and len(kinds) == 2 and "null" in kinds and kinds - {"null"} <= _TYPES:
            return kinds
    raise ValueError(f"property {_name(name)}: unsupported type")


def _check_property(name: str, prop: Json, *, nested: bool) -> None:
    if not isinstance(prop, Mapping):
        raise ValueError(f"property {_name(name)}: a property schema is an object")
    allowed = _PROPERTY_KEYS - {"items", "additionalProperties"} if nested else _PROPERTY_KEYS
    if extra := set(prop) - allowed:
        raise ValueError(f"property {_name(name)}: unsupported keywords {sorted(map(str, extra))!r:.200}")
    if "type" not in prop:
        raise ValueError(f"property {_name(name)}: missing type")
    kind = min(_kinds(name, prop["type"]) - {"null"})
    if (kind == "object") != (prop.get("additionalProperties") is True) or (kind == "object" and nested):
        raise ValueError(f"property {_name(name)}: an object needs additionalProperties true, at the top")
    if "description" in prop and not isinstance(prop["description"], str):
        raise ValueError(f"property {_name(name)}: description is a string")
    for bound in ("minimum", "maximum"):
        if bound in prop and (kind not in ("integer", "number") or not _is_number(prop[bound])):
            raise ValueError(f"property {_name(name)}: {bound} is a finite number on an integer or number")
    if "maxLength" in prop:
        limit = prop["maxLength"]
        if kind != "string" or not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError(f"property {_name(name)}: maxLength is a non-negative integer on a string")
    if "items" in prop and kind != "array":
        raise ValueError(f"property {_name(name)}: items is allowed only on an array")
    if "items" in prop:
        _check_property(f"{name}[]", prop["items"], nested=True)
    if "enum" in prop:
        enum = prop["enum"]
        if not _is_list(enum) or not enum:
            raise ValueError(f"property {_name(name)}: enum is a non-empty list")
        for value in enum:
            if kind in ("array", "object") or _type_error(prop, value) is not None:
                raise ValueError(f"property {_name(name)}: enum values match its type")


# --- check_args ----------------------------------------------------------------------


def check_args(schema: JsonObject, args: JsonObject) -> JsonObject:
    if not isinstance(args, Mapping):
        raise ValueError("arguments are an object")
    _check_json(args)
    properties = schema.get("properties")
    assert isinstance(properties, Mapping)
    for name in args:
        if name not in properties:
            raise ValueError(f"unknown property {_name(name)}")
    required = schema.get("required", ())
    assert _is_list(required)
    for name in required:
        if not isinstance(name, str) or name not in args:
            raise ValueError(f"missing required property {_name(name)}")
    for name, value in args.items():
        prop = properties[name]
        assert isinstance(prop, Mapping)
        _check_value(name, prop, value)
    return args


def _check_json(args: JsonObject) -> None:
    """Refuse non-JSON values, NaN, infinities and nesting past
    ``MAX_JSON_DEPTH``, without recursing.
    """
    stack: list[tuple[object, int]] = [(args, 1)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, Mapping):
            children = list(value.values())
            if not all(isinstance(k, str) for k in value):
                raise ValueError("object keys are strings")
        elif _is_list(value):
            children = list(value)
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("NaN and infinities aren't accepted")
        elif value is None or isinstance(value, (str, int, float)):
            continue
        else:
            raise ValueError("arguments are JSON values")
        if children and depth >= MAX_JSON_DEPTH:
            raise ValueError(f"arguments nest more than {MAX_JSON_DEPTH} deep")
        stack.extend((child, depth + 1) for child in children)


def _fits(kind: str, value: Json) -> bool:
    match kind:
        case "string":
            return isinstance(value, str)
        case "integer":
            return isinstance(value, int) and not isinstance(value, bool)
        case "number":
            return _is_number(value)
        case "boolean":
            return isinstance(value, bool)
        case "array":
            return _is_list(value)
        case "object":
            return isinstance(value, Mapping)
        case _:
            return value is None


def _type_error(prop: Mapping[str, Json] | None, value: Json) -> str | None:
    """Why ``value`` fails ``prop``'s type and bounds, never quoting it.
    ``prop`` None is the items of an array without ``items``.
    """
    kinds = _kinds("", prop["type"]) if prop is not None else _SCALARS
    if not any(_fits(k, value) for k in kinds):
        return f"must be of type {' or '.join(sorted(kinds))}"
    if prop is None:
        return None
    if _is_number(value):
        lo, hi = prop.get("minimum"), prop.get("maximum")
        if isinstance(lo, (int, float)) and value < lo:
            return "is below its minimum"
        if isinstance(hi, (int, float)) and value > hi:
            return "is above its maximum"
    limit = prop.get("maxLength")
    if isinstance(value, str) and isinstance(limit, int) and len(value) > limit:
        return "is longer than its maxLength"
    return None


def _check_value(name: str, prop: Mapping[str, Json] | None, value: Json) -> None:
    error = _type_error(prop, value)
    if error is None and prop is not None and "enum" in prop:
        enum = prop["enum"]
        if not _is_list(enum) or value not in enum:
            error = "isn't one of its enum values"
    if error is not None:
        raise ValueError(f"property {_name(name)} {error}")
    if _is_list(value):
        items = prop.get("items") if prop is not None else None
        assert items is None or isinstance(items, Mapping)
        for i, item in enumerate(value):
            _check_value(f"{name}[{i}]", items, item)


# --- tool_spec -----------------------------------------------------------------------


def tool_spec(cls: type[AgentTool]) -> ToolSpec:
    from kelpye.interfaces.runtime.agent import TOOL_PREFIX

    name = cls.name
    rest = name[len(TOOL_PREFIX):] if isinstance(name, str) and name.startswith(TOOL_PREFIX) else ""
    if not rest[:1].isascii() or not rest[:1].isalpha():
        raise ValueError(f"an AgentTool's name is {TOOL_PREFIX!r} and a lower-case letter, then more: {name!r:.70}")
    description = getattr(cls, "description", None)
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"AgentTool {cls.name!r:.70} has no description")
    schema = check_schema(cls.input_schema)
    if cls.targets:
        properties = schema["properties"]
        assert isinstance(properties, Mapping)
        if taken := set(_TARGETS) & set(properties):
            raise ValueError(f"AgentTool {cls.name!r:.70} declares {sorted(taken)}, which targets adds")
        schema = {**schema, "properties": {**properties, **_TARGETS}}
    return ToolSpec(name, description, schema, read_only=cls.read_only is True)
