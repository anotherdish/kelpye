"""The JSON Schema subset of Agent Tools (ui/agent.py ``check_schema`` and
``check_args``). Arguments come from an untrusted agent.
"""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.ui.agent import MAX_JSON_DEPTH, MAX_SCHEMA_DEPTH, Json, JsonObject, check_args, check_schema


def obj(properties: dict[str, Json], required: list[Json] | None = None) -> dict[str, Json]:
    schema: dict[str, Json] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required is not None:
        schema["required"] = required
    return schema


FULL = obj(
    {
        "s": {"type": "string", "description": "a string", "maxLength": 8},
        "i": {"type": "integer", "minimum": 0, "maximum": 10},
        "n": {"type": "number", "minimum": -1.5, "maximum": 1.5},
        "b": {"type": "boolean"},
        "e": {"type": "string", "enum": ["a", "b"]},
        "xs": {"type": "array", "items": {"type": "integer", "maximum": 3}},
        "maybe": {"type": ["string", "null"]},
    },
    ["s"],
)


# --- check_schema -------------------------------------------------------------------


def test_check_schema_returns_a_schema_in_the_subset() -> None:
    assert check_schema(FULL) == FULL


def test_check_schema_accepts_no_properties_and_no_required() -> None:
    schema = obj({})
    assert check_schema(schema) == schema


@pytest.mark.parametrize("kind", ["string", "integer", "number", "boolean", "array"])
def test_check_schema_accepts_each_type_alone_or_with_null(kind: str) -> None:
    check_schema(obj({"p": {"type": kind}}))
    check_schema(obj({"p": {"type": [kind, "null"]}}))


BAD_SCHEMAS: dict[str, Json] = {
    "bare nested object": obj({"o": {"type": "object"}}),
    "nested properties": obj({"o": {"type": "string", "properties": {}}}),
    "object items": obj({"xs": {"type": "array", "items": {"type": "object"}}}),
    "items in items": obj({"xs": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}),
    "pattern": obj({"s": {"type": "string", "pattern": "^a"}}),
    "format": obj({"s": {"type": "string", "format": "uri"}}),
    "ref": obj({"s": {"$ref": "#/x"}}),
    "one of": obj({"s": {"oneOf": [{"type": "string"}]}}),
    "default": obj({"s": {"type": "string", "default": "x"}}),
    "two types": obj({"s": {"type": ["string", "integer"]}}),
    "unknown type": obj({"s": {"type": "date"}}),
    "no additionalProperties": {"type": "object", "properties": {}},
    "additionalProperties true": {"type": "object", "properties": {}, "additionalProperties": True},
    "additionalProperties schema": {"type": "object", "properties": {}, "additionalProperties": {}},
    "top level not an object": {"type": "array", "items": {"type": "string"}, "additionalProperties": False},
    "unknown top-level keyword": {**obj({}), "patternProperties": {}},
}


@pytest.mark.security
@pytest.mark.parametrize("schema", BAD_SCHEMAS.values(), ids=BAD_SCHEMAS.keys())
def test_check_schema_refuses_what_the_subset_leaves_out(schema: JsonObject) -> None:
    with pytest.raises(ValueError):
        check_schema(schema)


# --- check_args: types --------------------------------------------------------------


def test_check_args_returns_valid_args() -> None:
    args: dict[str, Json] = {"s": "x", "i": 3, "n": 0.5, "b": False, "e": "a", "xs": [1, 2], "maybe": None}
    assert check_args(FULL, args) == args


def test_check_args_accepts_an_integer_as_a_number() -> None:
    check_args(FULL, {"s": "x", "n": 1})


@pytest.mark.security
@pytest.mark.parametrize("prop", ["i", "n"])
def test_a_bool_is_neither_an_integer_nor_a_number(prop: str) -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", prop: True})


def test_a_float_is_not_an_integer_even_when_whole() -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", "i": 1.0})


@pytest.mark.security
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nan_and_infinities_are_refused(value: float) -> None:
    schema = obj({"n": {"type": "number"}})
    with pytest.raises(ValueError):
        check_args(schema, {"n": value})


@pytest.mark.security
def test_an_unknown_property_is_refused() -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", "extra": 1})


def test_a_missing_required_property_is_refused() -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"i": 1})


def test_a_string_is_not_a_boolean() -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", "b": "true"})


# --- check_args: constraints --------------------------------------------------------


def test_enum_is_enforced() -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", "e": "c"})


@pytest.mark.parametrize("args", [{"i": -1}, {"i": 11}, {"n": -2}, {"n": 1.6}])
def test_minimum_and_maximum_are_enforced(args: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", **args})


def test_minimum_and_maximum_are_inclusive() -> None:
    check_args(FULL, {"s": "x", "i": 0, "n": 1.5})
    check_args(FULL, {"s": "x", "i": 10, "n": -1.5})


def test_max_length_is_enforced() -> None:
    check_args(FULL, {"s": "x" * 8})
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x" * 9})


@pytest.mark.parametrize("xs", [[1, "2"], [1, 4], [True], "12", {"0": 1}])
def test_items_are_enforced(xs: Any) -> None:
    with pytest.raises(ValueError):
        check_args(FULL, {"s": "x", "xs": xs})


def test_null_is_accepted_only_in_a_null_union() -> None:
    check_args(FULL, {"s": "x", "maybe": None})
    with pytest.raises(ValueError):
        check_args(FULL, {"s": None})


@pytest.mark.security
def test_values_nested_past_max_json_depth_are_refused() -> None:
    deep: Json = []
    for _ in range(MAX_JSON_DEPTH + 5):
        deep = [deep]
    with pytest.raises(ValueError):
        check_args(obj({"xs": {"type": "array"}}), {"xs": deep})


# --- check_args: errors -------------------------------------------------------------


SECRET = "s3cr3t-value"
NAMED = obj(
    {
        "title": {"type": "string", "maxLength": 8},
        "mode": {"type": "string", "enum": ["a", "b"]},
        "count": {"type": "integer"},
        "tags": {"type": "array", "items": {"type": "integer"}},
    }
)


@pytest.mark.security
@pytest.mark.parametrize(
    "args",
    [
        {"title": SECRET},
        {"mode": SECRET},
        {"count": SECRET},
        {"tags": [SECRET]},
    ],
    ids=["maxLength", "enum", "type", "items"],
)
def test_the_error_names_the_property_but_never_its_value(args: dict[str, Json]) -> None:
    [prop] = args
    with pytest.raises(ValueError) as error:
        check_args(NAMED, args)
    assert prop in str(error.value)
    assert SECRET not in str(error.value)


# --- closed objects -----------------------------------------------------------------


SELECTOR = obj({"file": {"type": "string"}, "symbol": {"type": "string", "minLength": 1}}, ["file"])
NESTED = obj(
    {
        "selector": SELECTOR,
        "notes": {"type": "array", "items": {**obj({"text": {"type": "string"}}, ["text"]), "description": "a note"}},
    },
    ["selector"],
)


def nest(depth: int) -> dict[str, Json]:
    """A tool schema whose closed objects nest ``depth`` deep, itself included."""
    schema = obj({"leaf": {"type": "string"}})
    for _ in range(depth - 1):
        schema = obj({"o": schema})
    return schema


def test_check_schema_accepts_closed_nested_objects_and_arrays_of_them() -> None:
    assert check_schema(NESTED) == NESTED


def test_check_schema_accepts_closed_objects_up_to_max_schema_depth() -> None:
    check_schema(nest(MAX_SCHEMA_DEPTH))
    with pytest.raises(ValueError):
        check_schema(nest(MAX_SCHEMA_DEPTH + 1))


# --- tagged unions ------------------------------------------------------------------


def branch(tag: str, **properties: Json) -> dict[str, Json]:
    return obj({"kind": {"type": "string", "const": tag}, **properties}, ["kind", *properties])


UNION: dict[str, Json] = {
    "oneOf": [branch("file", path={"type": "string"}), branch("symbol", name={"type": "string"})],
    "description": "what to point at",
}
TAGGED = obj({"target": UNION, "targets": {"type": "array", "items": UNION, "minItems": 1, "maxItems": 3}})


def test_check_schema_accepts_a_one_of_tagged_by_a_required_string_const() -> None:
    assert check_schema(TAGGED) == TAGGED


def test_check_schema_accepts_length_and_count_bounds() -> None:
    check_schema(obj({"s": {"type": "string", "minLength": 0, "maxLength": 4}, "xs": {"type": "array", "minItems": 2}}))


BAD_SHAPES: dict[str, Json] = {
    "open nested object": obj({"o": obj({"p": {"type": "object", "additionalProperties": True}})}),
    "nested required undeclared": obj({"o": obj({"a": {"type": "string"}}, ["b"])}),
    "nested no additionalProperties": obj({"o": {"type": "object", "properties": {}}}),
    "nested object type list": obj({"o": {**obj({}), "type": ["object", "null"]}}),
    "union without a common tag": obj({"u": {"oneOf": [branch("a"), obj({"x": {"type": "string"}}, ["x"])]}}),
    "union tag not required": obj({"u": {"oneOf": [branch("a"), obj({"kind": {"type": "string", "const": "b"}})]}}),
    "union duplicate tags": obj({"u": {"oneOf": [branch("a"), branch("a")]}}),
    "union non-object branch": obj({"u": {"oneOf": [branch("a"), {"type": "string"}]}}),
    "union with type": obj({"u": {**UNION, "type": "object"}}),
    "empty union": obj({"u": {"oneOf": []}}),
    "union tag not a string": obj({"u": {"oneOf": [obj({"kind": {"type": "integer", "const": 1}}, ["kind"])]}}),
    "const on an integer": obj({"i": {"type": "integer", "const": 1}}),
    "const not a string": obj({"s": {"type": "string", "const": 1}}),
    "minItems on a string": obj({"s": {"type": "string", "minItems": 1}}),
    "maxItems negative": obj({"xs": {"type": "array", "maxItems": -1}}),
    "minLength on an array": obj({"xs": {"type": "array", "minLength": 1}}),
    "minLength negative": obj({"s": {"type": "string", "minLength": -1}}),
    "minLength a bool": obj({"s": {"type": "string", "minLength": True}}),
    "defs": {**obj({}), "$defs": {}},
    "any of": obj({"s": {"anyOf": [{"type": "string"}]}}),
    "title": obj({"s": {"type": "string", "title": "S"}}),
    "nested title": obj({"o": {**obj({}), "title": "O"}}),
    "nested ref": obj({"o": obj({"r": {"$ref": "#/$defs/x"}})}),
}


@pytest.mark.security
@pytest.mark.parametrize("schema", BAD_SHAPES.values(), ids=BAD_SHAPES.keys())
def test_check_schema_refuses_malformed_nesting_unions_and_bounds(schema: JsonObject) -> None:
    with pytest.raises(ValueError):
        check_schema(schema)


# --- check_args: nesting ------------------------------------------------------------


ANNOTATIONS = obj(
    {"annotations": {"type": "array", "items": obj({"selector": SELECTOR}, ["selector"])}},
    ["annotations"],
)


def test_check_args_accepts_valid_nested_values() -> None:
    args: dict[str, Json] = {"annotations": [{"selector": {"file": "a.py", "symbol": "f"}}]}
    assert check_args(ANNOTATIONS, args) == args


@pytest.mark.security
@pytest.mark.parametrize(
    ("args", "path"),
    [
        ({"selector": {"file": "a", "extra": SECRET}}, "annotations[2].selector.extra"),
        ({"selector": {"symbol": SECRET}}, "annotations[2].selector.file"),
        ({"selector": {"file": "a", "symbol": ""}}, "annotations[2].selector.symbol"),
        ({"selector": {"file": "a", "symbol": 7}}, "annotations[2].selector.symbol"),
        ({"selector": SECRET}, "annotations[2].selector"),
    ],
    ids=["unknown", "missing", "minLength", "type", "not an object"],
)
def test_check_args_names_the_nested_path_but_never_the_value(args: dict[str, Json], path: str) -> None:
    good: dict[str, Json] = {"selector": {"file": "a"}}
    with pytest.raises(ValueError) as error:
        check_args(ANNOTATIONS, {"annotations": [good, good, args]})
    assert path in str(error.value)
    assert SECRET not in str(error.value)


# --- check_args: unions -------------------------------------------------------------


def test_check_args_validates_a_union_by_its_tag() -> None:
    check_args(TAGGED, {"target": {"kind": "file", "path": "a"}, "targets": [{"kind": "symbol", "name": "f"}]})
    with pytest.raises(ValueError, match=r"target\.name"):
        check_args(TAGGED, {"target": {"kind": "file", "name": "f"}})


@pytest.mark.security
@pytest.mark.parametrize(
    "target", [{"path": SECRET}, {"kind": SECRET, "path": "a"}, {"kind": 1, "path": "a"}],
    ids=["missing tag", "unknown tag", "tag not a string"],
)
def test_a_bad_union_tag_lists_the_allowed_tags(target: dict[str, Json]) -> None:
    with pytest.raises(ValueError) as error:
        check_args(TAGGED, {"targets": [target]})
    message = str(error.value)
    assert "targets[0]" in message and "kind" in message
    assert "'file'" in message and "'symbol'" in message
    assert SECRET not in message


def test_a_union_value_is_an_object() -> None:
    with pytest.raises(ValueError):
        check_args(TAGGED, {"target": "file"})


# --- check_args: const and bounds ---------------------------------------------------


def test_const_is_enforced() -> None:
    schema = obj({"s": {"type": "string", "const": "x"}})
    check_args(schema, {"s": "x"})
    with pytest.raises(ValueError):
        check_args(schema, {"s": "y"})


@pytest.mark.parametrize("xs", [[], [{"kind": "file", "path": "a"}] * 4])
def test_min_and_max_items_are_enforced(xs: list[Json]) -> None:
    check_args(TAGGED, {"targets": [{"kind": "file", "path": "a"}] * 3})
    with pytest.raises(ValueError):
        check_args(TAGGED, {"targets": xs})


def test_min_length_is_enforced() -> None:
    schema = obj({"s": {"type": "string", "minLength": 2}})
    check_args(schema, {"s": "ab"})
    with pytest.raises(ValueError):
        check_args(schema, {"s": "a"})
