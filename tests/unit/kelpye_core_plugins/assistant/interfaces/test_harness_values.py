"""``ClaudeCode``, ``Codex`` and ``assistant.harnesses``."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from kelpye.interfaces.runtime.agent_sessions import McpServer, bridge_server
from kelpye.interfaces.runtime.harness import Harness, HarnessStart
from kelpye.interfaces.ui.agent import TOKEN_BYTES
from kelpye_core_plugins.assistant.interfaces import HARNESSES
from kelpye_core_plugins.assistant.interfaces.harnesses import ClaudeCode, Codex

TOKEN = b"\xab" * TOKEN_BYTES
BRIDGE = bridge_server(Path("/run/k.sock"), TOKEN)
OTHER = McpServer("play.wright", "/bin/p", ("--a", 'b "c"'), MappingProxyType({"P_KEY": "s3cret"}))


def start(**kw: Any) -> HarnessStart:
    return HarnessStart(Path("/p"), (BRIDGE, OTHER), **kw)


@pytest.mark.security
@pytest.mark.parametrize("harness", [ClaudeCode(), Codex(), Harness(("x",))])
def test_no_secret_is_in_an_argument_or_shown(harness: Harness) -> None:
    c = harness.command(start(prompt=" hi"))
    assert not any(s in " ".join(c.args) + repr(c) for s in (TOKEN.hex(), "s3cret"))
    assert "s3cret" not in repr(Harness(("x",), {"K": "s3cret"}))


def test_claude_code_is_handed_every_server_in_a_file() -> None:
    c = ClaudeCode(("claude", "--add-dir", "lib")).command(start(prompt=" hi"))
    assert c.args == ("--add-dir", "lib", "--plugin-dir", "/p/mod", "--mcp-config", "/p/mcp.json", "--", " hi")
    servers = json.loads(c.files["mcp.json"])["mcpServers"]
    assert servers["kelpye"]["env"] == dict(BRIDGE.env) and servers["play.wright"]["args"] == list(OTHER.args)
    assert c.servers == ("kelpye", "play.wright") and not c.env
    assert ClaudeCode().command(start(resume=True)).args[-1] == "--resume"


def test_claude_codes_mod_can_be_left_out_and_needs_the_bridge() -> None:
    assert ClaudeCode().command(start()).linked
    for c in (ClaudeCode(mod=False).command(start()), ClaudeCode().command(HarnessStart(Path("/p"), (OTHER,)))):
        assert not c.linked and "--plugin-dir" not in c.args and list(c.files) == ["mcp.json"]


def test_codex_is_handed_every_server_in_options_and_the_environment() -> None:
    c = Codex().command(start(prompt=" hi"))
    # As Codex reads it: the key split at every ".", whatever its quotes, and the value as TOML.
    [option] = [b for a, b in zip(c.args, c.args[1:], strict=False) if a == "-c"]
    key, _, value = option.partition("=")
    assert key.split(".") == ["mcp_servers"]
    servers = tomllib.loads(f"v = {value}")["v"]
    assert list(servers) == ["kelpye", "play.wright"]
    assert servers["play.wright"] == {"command": "/bin/p", "args": list(OTHER.args), "env_vars": ["P_KEY"]}
    assert c.env == {**BRIDGE.env, **OTHER.env} and c.args[-1] == " hi"
    assert Codex().command(start(resume=True)).args[-1] == "resume"


def test_codex_leaves_out_a_server_that_needs_another_value_of_a_variable() -> None:
    twin = McpServer("twin", "/bin/t", (), MappingProxyType({"P_KEY": "different"}))
    c = Codex().command(HarnessStart(Path("/p"), (OTHER, twin)))
    assert c.servers == ("play.wright",) and c.env == {"P_KEY": "s3cret"}


@pytest.mark.parametrize("make", [lambda: Harness(()), lambda: Harness(("a\0",)), lambda: Harness("claude"),  # type: ignore[arg-type]
                                  lambda: Harness(("x",), {"A=B": "1"}), lambda: Harness(("x",), {"A": "\0"})])
def test_what_no_program_can_be_started_with_is_refused(make: Any) -> None:
    with pytest.raises(ValueError):
        make()


@pytest.mark.security
def test_only_init_py_names_harnesses() -> None:
    assert HARNESSES.user_only and HARNESSES.read_at == "global"
    assert HARNESSES.validate is not None
    for bad in ({"Bad Name": ClaudeCode()}, {"x": ("claude",)}, ["claude"]):
        with pytest.raises(ValueError):
            HARNESSES.validate(bad)
