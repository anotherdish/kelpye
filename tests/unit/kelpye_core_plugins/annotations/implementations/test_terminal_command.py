"""Annotating a terminal command's output: the terminal Plugin answers
``CommandOutput`` with the output's lines in the copy-mode text, so the
annotation shows once copy mode does, and follows later snapshots."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye_core_plugins import TerminalPlugin
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD
from kelpye_core_plugins.annotations.interfaces.service import Resolved, StaleReason
from kelpye_core_plugins.terminal.interfaces import AGENT_HISTORY, AGENT_RUN
from tests.unit.interfaces.harness import agent, allow_agents, async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.helpers import env, quote

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash isn't installed")


def terminal(api: UserApi) -> None:
    assert BASH is not None
    api.enable(TerminalPlugin, shell=(BASH,))
    allow_agents(api)
    api.values.update(AGENT_PERMISSIONS, {"terminal-*": "allow"})


def ok(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


@async_test
async def test_a_commands_output_is_annotated_once_copy_mode_shows_it(tmp_path: Path) -> None:
    async with env(tmp_path, terminal) as e:
        channel = await agent(e.api, e.d)
        ran = ok(await channel.call(AGENT_RUN, {"command": "printf 't-a\\nt-b\\nt-c\\n'"}))
        [record] = ok(await channel.call(AGENT_HISTORY, {"terminal": ran["terminal"], "limit": 1}))["records"]
        added = ok(await channel.call(AGENT_ADD, {"annotations": [{
            "selector": {"kind": "terminal-command", "command": record["id"], "terminal": ran["terminal"]},
            "body": "three lines"}]}))
        [row] = added["annotations"]
        assert row["stale"]["reason"] == StaleReason.NOT_SHOWN.value  # placed; shown once copy mode is

        b = e.api.buffers.named(ran["terminal"])
        assert b is not None
        v = client(e.api).view
        v.show(b)
        await e.d.press("C-\\ C-n")

        def shown() -> bool:
            p = e.annotations.get(row["id"])
            return p is not None and isinstance(p.resolution, Resolved)

        await until(shown)
        p = e.annotations.get(row["id"])
        assert p is not None and p.resolution.range is not None
        text = v.buffer.text
        r = p.resolution.range
        lines = [text.line(n).rstrip() for n in range(r.start.line, r.end.line + 1)]
        assert lines == ["t-a", "t-b", "t-c"]


@async_test
async def test_an_unknown_command_fails_the_add(tmp_path: Path) -> None:
    async with env(tmp_path, terminal) as e:
        channel = await agent(e.api, e.d)
        ran = ok(await channel.call(AGENT_RUN, {"command": "true"}))
        result = await channel.call(AGENT_ADD, {"annotations": [{
            "selector": {"kind": "terminal-command", "command": 10**6, "terminal": ran["terminal"]}, "body": "x"}]})
        assert result.is_error and "no command" in result.content[0].text  # type: ignore[union-attr]
        assert not e.annotations.placed()


@async_test
async def test_relative_paths_from_a_terminal_follow_its_shells_directory(tmp_path: Path) -> None:
    async with env(tmp_path, terminal) as e:
        channel = await agent(e.api, e.d)
        ran = ok(await channel.call(AGENT_RUN, {"command": "cd pkg"}))  # started at the Workspace root
        b = e.api.buffers.named(ran["terminal"])
        assert b is not None
        client(e.api).view.show(b)
        await until(lambda: b.directory == Location.parse((e.root / "pkg").as_uri()))
        added = ok(await channel.call(AGENT_ADD, {"annotations": [{"selector": quote("return x"), "body": "x"}]}))
        assert "stale" not in added["annotations"][0]

        ok(await channel.call(AGENT_RUN, {"command": "cd ../..", "terminal": ran["terminal"]}))  # out of it
        await until(lambda: b.directory == Location.parse(tmp_path.as_uri()))
        result = await channel.call(AGENT_ADD, {"annotations": [{"selector": quote("return x"), "body": "x"}]})
        assert result.is_error and "isn't in an open one" in result.content[0].text  # type: ignore[union-attr]
