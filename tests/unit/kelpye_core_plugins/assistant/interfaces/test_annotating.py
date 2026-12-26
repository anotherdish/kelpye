"""Which files an agent may annotate, and where its paths start: a session the
user started in kelpye also reaches the Workspace it works in; one from
outside, which chose its own directory, doesn't."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.ui.agent import Peer, TextContent, ToolResult
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD
from kelpye_core_plugins.annotations.interfaces.service import Annotations
from tests.unit.interfaces.harness import agent, async_test
from tests.unit.interfaces.runtime.harness_helpers import bind, fake, launched, token_of
from tests.unit.interfaces.ui.ui_helpers import client
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env


def note(path: str) -> dict[str, Any]:
    return {"annotations": [{"selector": {"kind": "file", "path": path}, "body": "t-note"}]}


@asynccontextmanager
async def two(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[tuple[Env, Path]]:
    """One Workspace is Current; ``other`` is another, trusted one, none of its files open."""
    async with env(monkeypatch, tmp_path, permissions={AGENT_ADD: "allow"}) as e:
        other = tmp_path / "other"
        (other / ".git").mkdir(parents=True)
        (other / "x.py").write_text("x\n")
        (tmp_path / "secret").write_text("s\n")
        at = Location(LOCAL, other)
        await e.api.workspaces.open(at)
        await e.api.workspaces.trust(at, TrustSource.COMMAND)
        assert client(e.api).workspace.root.path == e.root
        yield e, other


def placed(e: Env) -> list[str]:
    return sorted(str(p.resolution.location.path) for p in e.api.service(Annotations).placed())


def text(r: ToolResult) -> str:
    [c] = r.content
    assert isinstance(c, TextContent)
    return c.text


@pytest.mark.security
@async_test
async def test_one_the_user_started_reaches_its_own_workspace_and_no_further(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with two(monkeypatch, tmp_path) as (e, other):
        _, start = await launched(e.api, e.notes, fake(e.notes), directory=Location(LOCAL, other))
        channel = await bind(e.api, token_of(start), start["pid"])
        assert not (await channel.call(AGENT_ADD, note("x.py"))).is_error
        assert (await channel.call(AGENT_ADD, note(str(tmp_path / "secret")))).is_error
        assert not (await channel.call(AGENT_ADD, note(str(e.root / "m.py")))).is_error
        assert placed(e) == sorted([str(other / "x.py"), str(e.root / "m.py")])


@pytest.mark.security
@async_test
async def test_one_from_outside_starts_paths_where_it_works_but_reaches_only_the_current_workspace(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with two(monkeypatch, tmp_path) as (e, other):
        there = await agent(e.api, e.d, peer=Peer(4242, cwd=str(other)))
        refused = await there.call(AGENT_ADD, note("x.py"))
        assert refused.is_error and "outside the Workspace" in text(refused) and placed(e) == []
        here = await agent(e.api, e.d, peer=Peer(4243, cwd=str(e.root)))
        got = await here.call(AGENT_ADD, note("m.py"))
        assert not got.is_error and json.loads(text(got))["annotations"][0]["path"] == "m.py"
        assert placed(e) == [str(e.root / "m.py")]
