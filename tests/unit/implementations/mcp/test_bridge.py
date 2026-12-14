"""The MCP Bridge's pure mappings (implementations/mcp/bridge.py)."""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

import base64

import mcp_types as types

from kelpye.implementations.mcp.bridge import agent_name, agent_version, hello_from, to_result, to_tool
from kelpye.interfaces.ui.agent import AgentHello, ImageContent, TextContent, ToolResult, ToolSpec

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "additionalProperties": False}


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("claude-code", "claude-code"),
        ("Claude Code 2.1", "Claude Code 2.1"),
        ("a/b\x1b[31m‮", "a-b--31m-"),
        ("-._ lead", "lead"),
        ("‮‮", "agent"),
        ("", "agent"),
        ("x" * 40, "x" * 32),
    ],
)
def test_agent_names_are_sanitized_to_a_valid_hello(raw: str, name: str) -> None:
    assert agent_name(raw) == name
    AgentHello(1, agent_name(raw))


def test_agent_versions_are_printable_ascii_and_short() -> None:
    assert agent_version("1.0\né") == "1.0--"
    assert agent_version("9" * 80) == "9" * 64


def test_a_missing_client_info_is_named_agent() -> None:
    assert hello_from(None).name == "agent"
    hello = hello_from(types.Implementation(name="host‮", version="2\x00"))
    assert (hello.name, hello.version) == ("host-", "2-")


def test_a_tool_spec_becomes_an_mcp_tool_with_its_read_only_hint() -> None:
    tool = to_tool(ToolSpec("look", "Look.", SCHEMA, read_only=True))
    assert (tool.name, tool.description, tool.input_schema) == ("look", "Look.", SCHEMA)
    assert tool.annotations is not None and tool.annotations.read_only_hint is True
    assert to_tool(ToolSpec("edit", "", SCHEMA)).annotations == types.ToolAnnotations(read_only_hint=False)


def test_a_result_maps_text_images_and_is_error() -> None:
    png = b"\x89PNG\r\n\x1a\n"
    result = to_result(ToolResult((TextContent("hi"), ImageContent(png, "image/png")), is_error=True))
    assert result.is_error
    assert result.content == [
        types.TextContent(text="hi"),
        types.ImageContent(data=base64.b64encode(png).decode(), mime_type="image/png"),
    ]
    assert not to_result(ToolResult.json({"a": 1})).is_error
