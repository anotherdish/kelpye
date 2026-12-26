"""Implements ``ui.agent.check_schema``, ``ui.agent.check_args`` and
``runtime.agent.tool_spec``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from enum import Enum, auto
from typing import TYPE_CHECKING, TypeIs

from kelpye.interfaces.ui.agent import MAX_JSON_DEPTH, MAX_SCHEMA_DEPTH, Json, JsonObject, ToolSpec

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.agent import AgentTool

_TOP_KEYS = frozenset({"type", "properties", "required", "additionalProperties"})
_CLOSED_KEYS = _TOP_KEYS | {"description"}
_OPEN_KEYS = frozenset({"type", "description", "additionalProperties"})
_UNION_KEYS = frozenset({"oneOf", "description"})
_VALUE_KEYS: dict[str, frozenset[str]] = {
    "string": frozenset({"type", "description", "enum", "const", "minLength", "maxLength"}),
    "integer": frozenset({"type", "description", "enum", "minimum", "maximum"}),
    "number": frozenset({"type", "description", "enum", "minimum", "maximum"}),
    "boolean": frozenset({"type", "description", "enum"}),
    "array": frozenset({"type", "description", "items", "minItems", "maxItems"}),
}
_COUNTS = ("minLength", "maxLength", "minItems", "maxItems")
_TYPES = frozenset({"string", "integer", "number", "boolean", "array", "object"})
_SCALARS = frozenset({"string", "integer", "number", "boolean"})
_TARGETS: dict[str, Json] = {
    "client": {"type": "string", "description": "A Client id. Default: the Client holding view, else the active one."},
    "view": {"type": "string", "description": "A View id. Default: the Client's active View."},
}


class _Slot(Enum):
    """Where a property schema sits, which decides the shapes it may take."""

    TOOL_PROPERTY = auto()  # a property of the top level: may be an open object
    PROPERTY = auto()  # a property of a nested closed object
    ITEM = auto()  # an array's items: not an array


def _name(name: object) -> str:
    return f"{name!r:.120}"


def _join(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name


def _is_number(value: object) -> TypeIs[int | float]:
    if isinstance(value, float):
        return math.isfinite(value)
    return isinstance(value, int) and not isinstance(value, bool)


def _is_list(value: object) -> TypeIs[list[Json] | tuple[Json, ...]]:
    return isinstance(value, (list, tuple))


def _tag(branches: Sequence[Json]) -> tuple[str, dict[str, Mapping[str, Json]]] | None:
    """A tagged union's tag property and its branches by tag value: the
    first property the first branch requires that every branch requires as
    a distinct string ``const``.
    """
    objects = [b for b in branches if isinstance(b, Mapping)]
    if not objects or len(objects) != len(branches):
        return None
    first = objects[0].get("required", ())
    for name in first if _is_list(first) else ():
        if not isinstance(name, str):
            continue
        by_tag: dict[str, Mapping[str, Json]] = {t: b for b in objects if (t := _tag_value(b, name)) is not None}
        if len(by_tag) == len(objects):
            return name, by_tag
    return None


def _tag_value(branch: Mapping[str, Json], name: str) -> str | None:
    required, properties = branch.get("required", ()), branch.get("properties")
    if not _is_list(required) or name not in required or not isinstance(properties, Mapping):
        return None
    prop = properties.get(name)
    if not isinstance(prop, Mapping) or prop.get("type") != "string":
        return None
    const = prop.get("const")
    return const if isinstance(const, str) else None


# --- check_schema --------------------------------------------------------------------


def check_schema(schema: JsonObject) -> JsonObject:
    if not isinstance(schema, Mapping):
        raise ValueError("a tool schema is an object")
    if extra := set(schema) - _TOP_KEYS:
        raise ValueError(f"unsupported schema keywords: {sorted(map(str, extra))!r:.200}")
    _check_closed("", schema, 1)
    return schema


def _check_closed(path: str, schema: Mapping[str, Json], depth: int) -> None:
    """Check a closed object at ``depth``, its keywords already allowed."""
    where = f"property {_name(path)}: " if path else "a tool schema "
    if depth > MAX_SCHEMA_DEPTH:
        raise ValueError(f"{where}objects nest more than {MAX_SCHEMA_DEPTH} deep")
    if schema.get("type") != "object":
        raise ValueError(f'{where}needs "type": "object"')
    if schema.get("additionalProperties") is not False:
        raise ValueError(f'{where}needs "additionalProperties": false')
    if "description" in schema and not isinstance(schema["description"], str):
        raise ValueError(f"{where}description is a string")
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        raise ValueError(f'{where}needs "properties"')
    slot = _Slot.TOOL_PROPERTY if depth == 1 else _Slot.PROPERTY
    for name, prop in properties.items():
        if not isinstance(name, str):
            raise ValueError(f"{where}property names are strings")
        _check_property(_join(path, name), prop, depth, slot)
    required = schema.get("required", [])
    if not _is_list(required):
        raise ValueError(f'{where}"required" is a list')
    for name in required:
        if not isinstance(name, str) or name not in properties:
            raise ValueError(f"{where}required property {_name(name)} isn't declared")


def _kinds(name: str, kind: Json) -> frozenset[str]:
    """The JSON types a property takes, "null" included when declared."""
    if isinstance(kind, str) and kind in _TYPES:
        return frozenset({kind})
    if _is_list(kind):
        kinds = frozenset(k for k in kind if isinstance(k, str))
        if len(kind) == 2 and len(kinds) == 2 and "null" in kinds and kinds - {"null"} <= _TYPES:
            return kinds
    raise ValueError(f"property {_name(name)}: unsupported type")


def _check_property(name: str, prop: Json, depth: int, slot: _Slot) -> None:
    """Check a property schema inside a closed object at ``depth``."""
    if not isinstance(prop, Mapping):
        raise ValueError(f"property {_name(name)}: a property schema is an object")
    if "oneOf" in prop:
        _check_keys(name, prop, _UNION_KEYS)
        _check_union(name, prop, depth)
        return
    if "type" not in prop:
        raise ValueError(f"property {_name(name)}: missing type")
    kind = min(_kinds(name, prop["type"]) - {"null"})
    if kind == "object" and prop.get("additionalProperties") is True:
        if slot is not _Slot.TOOL_PROPERTY:
            raise ValueError(f"property {_name(name)}: an open object is only a top-level property")
        _check_keys(name, prop, _OPEN_KEYS)
    elif kind == "object":
        _check_keys(name, prop, _CLOSED_KEYS)
        _check_closed(name, prop, depth + 1)
        return
    elif kind == "array" and slot is _Slot.ITEM:
        raise ValueError(f"property {_name(name)}: an array's items aren't arrays")
    else:
        _check_keys(name, prop, _VALUE_KEYS[kind])
    if "description" in prop and not isinstance(prop["description"], str):
        raise ValueError(f"property {_name(name)}: description is a string")
    for bound in ("minimum", "maximum"):
        if bound in prop and not _is_number(prop[bound]):
            raise ValueError(f"property {_name(name)}: {bound} is a finite number")
    for count in _COUNTS:
        limit = prop.get(count, 0)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError(f"property {_name(name)}: {count} is a non-negative integer")
    if "const" in prop and not isinstance(prop["const"], str):
        raise ValueError(f"property {_name(name)}: const is a string")
    if "items" in prop:
        _check_property(f"{name}[]", prop["items"], depth, _Slot.ITEM)
    if "enum" in prop:
        enum = prop["enum"]
        if not _is_list(enum) or not enum:
            raise ValueError(f"property {_name(name)}: enum is a non-empty list")
        for value in enum:
            if _type_error(prop, value) is not None:
                raise ValueError(f"property {_name(name)}: enum values match its type")


def _check_keys(name: str, prop: Mapping[str, Json], allowed: frozenset[str]) -> None:
    if extra := set(prop) - allowed:
        raise ValueError(f"property {_name(name)}: unsupported keywords {sorted(map(str, extra))!r:.200}")


def _check_union(name: str, prop: Mapping[str, Json], depth: int) -> None:
    if "description" in prop and not isinstance(prop["description"], str):
        raise ValueError(f"property {_name(name)}: description is a string")
    branches = prop["oneOf"]
    if not _is_list(branches) or not branches:
        raise ValueError(f"property {_name(name)}: oneOf is a non-empty list")
    for branch in branches:
        if not isinstance(branch, Mapping) or branch.get("type") != "object" or "properties" not in branch:
            raise ValueError(f"property {_name(name)}: oneOf holds closed objects")
        _check_keys(name, branch, _CLOSED_KEYS)
        _check_closed(name, branch, depth + 1)
    if _tag(branches) is None:
        raise ValueError(f"property {_name(name)}: oneOf branches all require one string const tag, distinct per branch")


# --- check_args ----------------------------------------------------------------------


def check_args(schema: JsonObject, args: JsonObject) -> JsonObject:
    if not isinstance(args, Mapping):
        raise ValueError("arguments are an object")
    _check_json(args)
    _check_object("", schema, args)
    return args


def _check_object(path: str, schema: Mapping[str, Json], value: Mapping[str, Json]) -> None:
    properties = schema.get("properties")
    assert isinstance(properties, Mapping)
    for name in value:
        if name not in properties:
            raise ValueError(f"unknown property {_name(_join(path, name))}")
    required = schema.get("required", ())
    assert _is_list(required)
    for name in required:
        if not isinstance(name, str) or name not in value:
            raise ValueError(f"missing required property {_name(_join(path, str(name)))}")
    for name, item in value.items():
        prop = properties[name]
        assert isinstance(prop, Mapping)
        _check_value(_join(path, name), prop, item)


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
    """Why ``value`` fails ``prop``'s type, bounds, lengths and counts, never
    quoting it. ``prop`` None is the items of an array without ``items``.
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
    if isinstance(value, str) or _is_list(value):
        lo_key, hi_key = ("minLength", "maxLength") if isinstance(value, str) else ("minItems", "maxItems")
        lo, hi = prop.get(lo_key), prop.get(hi_key)
        if isinstance(lo, int) and len(value) < lo:
            return f"is shorter than its {lo_key}"
        if isinstance(hi, int) and len(value) > hi:
            return f"is longer than its {hi_key}"
    return None


def _check_value(name: str, prop: Mapping[str, Json] | None, value: Json) -> None:
    if prop is not None and "oneOf" in prop:
        _check_tagged(name, prop, value)
        return
    error = _type_error(prop, value)
    if error is None and prop is not None and "enum" in prop:
        enum = prop["enum"]
        if not _is_list(enum) or value not in enum:
            error = "isn't one of its enum values"
    if error is None and prop is not None and "const" in prop and value != prop["const"]:
        error = "isn't its const value"
    if error is not None:
        raise ValueError(f"property {_name(name)} {error}")
    if _is_list(value):
        items = prop.get("items") if prop is not None else None
        assert items is None or isinstance(items, Mapping)
        for i, item in enumerate(value):
            _check_value(f"{name}[{i}]", items, item)
    elif isinstance(value, Mapping) and prop is not None and "properties" in prop:
        _check_object(name, prop, value)


def _check_tagged(name: str, prop: Mapping[str, Json], value: Json) -> None:
    if not isinstance(value, Mapping):
        raise ValueError(f"property {_name(name)} must be of type object")
    branches = prop["oneOf"]
    assert _is_list(branches)
    found = _tag(branches)
    assert found is not None
    tag, by_tag = found
    allowed = sorted(by_tag)
    if tag not in value:
        raise ValueError(f"property {_name(name)} needs {tag!r}, one of {allowed!r}")
    given = value[tag]
    branch = by_tag.get(given) if isinstance(given, str) else None
    if branch is None:
        raise ValueError(f"property {_name(_join(name, tag))} isn't one of {allowed!r}")
    _check_object(name, branch, value)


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
    return ToolSpec(name, description, schema, read_only=cls.read_only is True, audience=cls.audience)
