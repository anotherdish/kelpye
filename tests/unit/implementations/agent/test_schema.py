"""What the schema helpers do beyond the ui/agent.py contract tests."""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.ui.agent import MAX_JSON_DEPTH, Json, check_args, check_schema

SCHEMA: dict[str, Json] = {
    "type": "object",
    "properties": {
        "n": {"type": "number", "maximum": 1},
        "i": {"type": "integer", "maximum": 1},
        "xs": {"type": "array"},
        "e": {"type": ["string", "null"], "enum": ["a", None]},
    },
    "additionalProperties": False,
}


@pytest.mark.security
@pytest.mark.parametrize("prop", ["n", "i"])
def test_a_huge_integer_is_compared_without_overflowing(prop: str) -> None:
    with pytest.raises(ValueError, match="maximum"):
        check_args(SCHEMA, {prop: 10**400})


def test_an_array_without_items_holds_scalars_only() -> None:
    check_args(SCHEMA, {"xs": ["a", 1, 2.5, True]})
    items: tuple[Json, ...] = ({"a": 1}, [1], None)
    for item in items:
        with pytest.raises(ValueError):
            check_args(SCHEMA, {"xs": [item]})


@pytest.mark.security
@pytest.mark.parametrize("value", [b"x", object(), {1: "a"}, {1, 2}])
def test_non_json_values_are_refused(value: Any) -> None:
    with pytest.raises(ValueError):
        check_args(SCHEMA, {"xs": [value]})


@pytest.mark.security
def test_depth_counts_objects_too() -> None:
    deep: Json = 1
    for _ in range(MAX_JSON_DEPTH):
        deep = {"k": deep}
    with pytest.raises(ValueError, match="deep"):
        check_args(SCHEMA, {"xs": deep})


def test_enum_may_hold_null_when_the_type_does() -> None:
    check_args(SCHEMA, {"e": None})


BAD: dict[str, dict[str, Json]] = {
    "enum of the wrong type": {"type": "integer", "enum": ["a"]},
    "empty enum": {"type": "string", "enum": []},
    "bool enum for an integer": {"type": "integer", "enum": [True]},
    "maxLength on an integer": {"type": "integer", "maxLength": 1},
    "minimum on a string": {"type": "string", "minimum": 1},
    "non-finite bound": {"type": "number", "maximum": float("inf")},
    "null alone": {"type": "null"},
    "null twice": {"type": ["null", "null"]},
    "no type": {"description": "x"},
}


@pytest.mark.parametrize("prop", BAD.values(), ids=BAD.keys())
def test_check_schema_refuses_incoherent_properties(prop: dict[str, Json]) -> None:
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {"p": prop}, "additionalProperties": False})


def test_required_must_name_declared_properties() -> None:
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {}, "required": ["p"], "additionalProperties": False})


OBJECT: dict[str, Json] = {
    "type": "object",
    "properties": {"o": {"type": "object", "additionalProperties": True}},
    "additionalProperties": False,
}


def test_an_object_property_with_additional_properties_holds_named_json_values() -> None:
    assert check_schema(OBJECT) == OBJECT
    check_args(OBJECT, {"o": {"a": 1, "b": "x", "c": [True]}})
    values: tuple[Json, ...] = ("x", [1], None)
    for value in values:
        with pytest.raises(ValueError):
            check_args(OBJECT, {"o": value})


@pytest.mark.parametrize("prop", [
    {"type": "object"},
    {"type": "object", "additionalProperties": False},
    {"type": "string", "additionalProperties": True},
    {"type": "array", "items": {"type": "object", "additionalProperties": True}},
    {"type": "object", "additionalProperties": True, "enum": [{}]},
], ids=["bare", "closed without properties", "on a string", "in items", "enum"])
def test_an_object_property_is_open_at_the_top_or_closed(prop: dict[str, Json]) -> None:
    with pytest.raises(ValueError):
        check_schema({"type": "object", "properties": {"p": prop}, "additionalProperties": False})
