"""Agent channel values (ui/agent.py): ``AgentHello``, ``ToolSpec``,
``ImageContent`` and ``ToolResult``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kelpye.interfaces.ui.agent import (
    MAX_DESCRIPTION,
    TOKEN_BYTES,
    AgentHello,
    ImageContent,
    Json,
    JsonObject,
    TextContent,
    ToolResult,
    ToolSpec,
)
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from kelpye.interfaces.ui.embed import IMAGE_TYPES

SCHEMA: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}


# --- AgentHello -------------------------------------------------------------------


@pytest.mark.parametrize("name", ["a", "claude-code", "Agent 2.1_x", "A" * 32])
def test_agent_hello_accepts_a_plain_name(name: str) -> None:
    assert AgentHello(PROTOCOL_VERSION, name).name == name


@pytest.mark.security
@pytest.mark.parametrize(
    "name", ["", " a", "-a", "A" * 33, "a/b", "a:b", "a\nb", "a‮b", "a​b", "é"]
)
def test_agent_hello_refuses_a_name_that_could_hide_characters(name: str) -> None:
    with pytest.raises(ValueError):
        AgentHello(PROTOCOL_VERSION, name)


@pytest.mark.parametrize("version", ["", "1.2.3", "~" * 64, "v 1 (beta)"])
def test_agent_hello_accepts_a_short_printable_version(version: str) -> None:
    assert AgentHello(PROTOCOL_VERSION, "a", version).version == version


@pytest.mark.security
@pytest.mark.parametrize("version", ["1" * 65, "1\n", "1\x00", "1é", "1‮"])
def test_agent_hello_refuses_a_long_or_unprintable_version(version: str) -> None:
    with pytest.raises(ValueError):
        AgentHello(PROTOCOL_VERSION, "a", version)


def test_agent_hello_carries_a_launch_token_of_exactly_token_bytes() -> None:
    assert AgentHello(PROTOCOL_VERSION, "a").token is None
    assert AgentHello(PROTOCOL_VERSION, "a", token=b"k" * TOKEN_BYTES).token == b"k" * TOKEN_BYTES


@pytest.mark.security
@pytest.mark.parametrize("token", [b"", b"k" * (TOKEN_BYTES - 1), b"k" * (TOKEN_BYTES + 1), "k" * TOKEN_BYTES])
def test_agent_hello_refuses_a_token_of_any_other_length_or_type(token: object) -> None:
    with pytest.raises(ValueError):
        AgentHello(PROTOCOL_VERSION, "a", token=token)  # type: ignore[arg-type]


@pytest.mark.security
def test_agent_hello_never_shows_its_token() -> None:
    token = bytes(range(TOKEN_BYTES))
    hello = AgentHello(PROTOCOL_VERSION, "a", token=token)
    assert token.hex() not in repr(hello) and repr(token) not in repr(hello)


# --- ToolSpec ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["a", "agent-state-get", "x9", "a" * 64])
def test_tool_spec_accepts_an_agent_tool_name(name: str) -> None:
    assert ToolSpec(name, "d", SCHEMA).name == name


@pytest.mark.parametrize("name", ["", "Get", "9a", "-a", "a" * 65, "a.b", "a b", "get_state"])
def test_tool_spec_refuses_a_bad_name(name: str) -> None:
    with pytest.raises(ValueError):
        ToolSpec(name, "d", SCHEMA)


def test_tool_spec_accepts_a_description_up_to_the_limit() -> None:
    assert len(ToolSpec("a", "d" * MAX_DESCRIPTION, SCHEMA).description) == MAX_DESCRIPTION


def test_tool_spec_refuses_a_description_over_the_limit() -> None:
    with pytest.raises(ValueError):
        ToolSpec("a", "d" * (MAX_DESCRIPTION + 1), SCHEMA)


def test_tool_spec_refuses_a_schema_outside_the_subset() -> None:
    nested: JsonObject = {
        "type": "object",
        "properties": {"o": {"type": "object"}},
        "additionalProperties": False,
    }
    with pytest.raises(ValueError):
        ToolSpec("a", "d", nested)


def test_tool_spec_is_not_read_only_by_default() -> None:
    assert ToolSpec("a", "d", SCHEMA).read_only is False


# --- ImageContent -----------------------------------------------------------------


@pytest.mark.parametrize("media_type", sorted(IMAGE_TYPES))
def test_image_content_accepts_the_embed_image_types(media_type: str) -> None:
    assert ImageContent(b"x", media_type).media_type == media_type


@pytest.mark.security
@pytest.mark.parametrize("media_type", ["image/gif", "image/svg+xml", "text/html", "", "IMAGE/PNG"])
def test_image_content_refuses_other_media_types(media_type: str) -> None:
    with pytest.raises(ValueError):
        ImageContent(b"x", media_type)


# --- ToolResult -------------------------------------------------------------------


def test_tool_result_text_is_one_text_content() -> None:
    assert ToolResult.text("hi") == ToolResult((TextContent("hi"),), False)
    assert ToolResult.text("bad", error=True).is_error is True


def test_tool_result_json_is_compact() -> None:
    result = ToolResult.json({"a": [1, 2], "b": None})
    assert result.content == (TextContent('{"a":[1,2],"b":null}'),)
    assert result.is_error is False


def test_tool_result_json_keeps_non_ascii() -> None:
    [text] = ToolResult.json({"name": "café ✓"}).content
    assert isinstance(text, TextContent) and text.text == '{"name":"café ✓"}'


def test_tool_result_json_puts_images_after_the_text() -> None:
    image = ImageContent(b"png", "image/png")
    result = ToolResult.json([1], image)
    assert result.content == (TextContent("[1]"), image)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf"), {"x": [float("nan")]}])
def test_tool_result_json_refuses_nan_and_infinities(value: Any) -> None:
    with pytest.raises(ValueError):
        ToolResult.json(value)


def test_tool_result_json_round_trips() -> None:
    value: dict[str, Json] = {"s": "x", "n": 1.5, "i": 2, "t": True, "l": [None]}
    [text] = ToolResult.json(value).content
    assert isinstance(text, TextContent) and json.loads(text.text) == value
