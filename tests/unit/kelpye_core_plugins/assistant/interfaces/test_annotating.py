"""Which files an agent may annotate, and where its paths start: a session the
user started in kelpye also reaches the Workspace it works in; one from
outside, which chose its own directory, doesn't."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent_sessions import Prompt
from kelpye.interfaces.ui.agent import Peer, TextContent, ToolResult
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD
from kelpye_core_plugins.annotations.interfaces.service import Annotations
from tests.unit.fakes.acp_agent import CallKelpye, Script
from tests.unit.interfaces.harness import agent, async_test
from tests.unit.interfaces.runtime.sessions_harness import CWD, NamedHost
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env

OTHER = Location.parse("/other")


def note(path: str) -> dict[str, Any]:
    return {"annotations": [{"selector": {"kind": "file", "path": path}, "body": "t-note"}]}


@asynccontextmanager
async def two(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *scripts: Script) -> AsyncIterator[Env]:
    """``/ws`` is Current; ``/other`` is another, trusted Workspace, none of its files open."""
    async with env(monkeypatch, tmp_path, *scripts, permissions={AGENT_ADD: "allow"}) as e:
        e.t.host.tree |= {PurePosixPath("/other"): None, PurePosixPath("/other/x.py"): b"x\n",
                          PurePosixPath("/secret"): b"s\n"}
        await e.api.workspaces.open(OTHER)
        await e.api.workspaces.trust(OTHER, TrustSource.COMMAND)
        assert client(e.api).workspace.root == CWD
        yield e


def placed(e: Env) -> list[str]:
    return [str(p.resolution.location.path) for p in e.api.service(Annotations).placed()]


@pytest.mark.security
@async_test
async def test_one_the_user_started_reaches_its_own_workspace_and_no_further(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = [CallKelpye(AGENT_ADD, note(p)) for p in ("x.py", "/secret", "/ws/m.py")]
    async with two(monkeypatch, tmp_path, Script(turns=[calls])) as e:
        info = await e.sessions.start("fake", directory=OTHER)
        await e.sessions.submit(info.id, Prompt.plain("go"), cause=None)
        await until(lambda: len(placed(e)) == 2)
        assert sorted(placed(e)) == ["/other/x.py", "/ws/m.py"]


@async_test
async def test_its_own_files_are_its_hosts_while_the_current_workspace_is_elsewhere(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    far = HostId("t-far")
    async with two(monkeypatch, tmp_path, Script(turns=[[CallKelpye(AGENT_ADD, note("x.py"))]])) as e:
        e.api.core.hosts._hosts[far] = NamedHost(far, {"/": None, "/other": None, "/other/x.py": b"far\n"})
        client(e.api).set_workspace(await e.api.workspaces.open(Location(far, OTHER.path)))
        info = await e.sessions.start("fake", directory=OTHER)
        await e.sessions.submit(info.id, Prompt.plain("go"), cause=None)
        await until(lambda: len(placed(e)) == 1)
        [p] = e.api.service(Annotations).placed()
        assert p.resolution.location == OTHER.child("x.py")
        outside = await agent(e.api, e.d, peer=Peer(4242, cwd="/other"))
        assert (await outside.call(AGENT_ADD, note("x.py"))).is_error  # never the far Host's file of that name


@pytest.mark.security
@async_test
async def test_one_from_outside_starts_paths_where_it_works_but_reaches_only_the_current_workspace(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with two(monkeypatch, tmp_path) as e:
        there = await agent(e.api, e.d, peer=Peer(4242, cwd="/other"))
        refused = await there.call(AGENT_ADD, note("x.py"))
        assert refused.is_error and "outside the Workspace" in text(refused) and placed(e) == []
        here = await agent(e.api, e.d, peer=Peer(4243, cwd="/ws"))
        got = await here.call(AGENT_ADD, note("m.py"))
        assert not got.is_error and json.loads(text(got))["annotations"][0]["path"] == "m.py"
        assert placed(e) == ["/ws/m.py"]


def text(r: ToolResult) -> str:
    [c] = r.content
    assert isinstance(c, TextContent)
    return c.text
