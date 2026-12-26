"""The MCP Bridge's pure mappings (implementations/mcp/bridge.py)."""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")

import base64
import os
from pathlib import Path

import mcp_types as types

from kelpye.__main__ import main, take_token
from kelpye.implementations.mcp import bridge
from kelpye.implementations.mcp.bridge import agent_name, agent_version, hello_from, to_result, to_tool
from kelpye.interfaces.ui.agent import (
    TOKEN_BYTES,
    TOKEN_ENV,
    AgentHello,
    Audience,
    ImageContent,
    TextContent,
    ToolResult,
    ToolSpec,
)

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
    assert tool.meta is None
    assert to_tool(ToolSpec("sync", "", SCHEMA, audience=Audience.HARNESS)).meta == {"ui": {"visibility": ["app"]}}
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


# --- the launch token ------------------------------------------------------------------


TOKEN = bytes(range(TOKEN_BYTES))


def test_hello_from_carries_the_launch_token() -> None:
    info = types.Implementation(name="claude-code", version="2")
    assert hello_from(info, TOKEN).token == TOKEN and hello_from(None, TOKEN).token == TOKEN
    assert hello_from(info).token is None


@pytest.mark.security
def test_kelpye_mcp_takes_the_token_out_of_its_environment_and_sends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    got: list[tuple[Path, bytes | None]] = []

    async def fake_serve(socket: Path, token: bytes | None = None) -> None:
        got.append((socket, token))
        assert TOKEN_ENV not in os.environ  # nothing the bridge starts inherits it

    monkeypatch.setattr(bridge, "serve_stdio", fake_serve)
    monkeypatch.setenv(TOKEN_ENV, TOKEN.hex())
    assert main(["mcp", "--socket", "/run/k/core.sock"]) == 0
    assert got == [(Path("/run/k/core.sock"), TOKEN)] and TOKEN_ENV not in os.environ


@pytest.mark.security
@pytest.mark.parametrize("raw", ["zz", "00" * (TOKEN_BYTES - 1), ""])
def test_a_malformed_token_is_removed_and_refused(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv(TOKEN_ENV, raw)
    with pytest.raises(ValueError):
        take_token()
    assert TOKEN_ENV not in os.environ


def test_without_the_variable_there_is_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    assert take_token() is None
