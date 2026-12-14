"""The JSON Schema subset of Agent Tools (ui/agent.py ``check_schema`` and
``check_args``). Arguments come from an untrusted agent.
"""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.ui.agent import MAX_JSON_DEPTH, Json, JsonObject, check_args, check_schema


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
    "nested object": obj({"o": {"type": "object"}}),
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
