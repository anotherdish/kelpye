"""``agent-llmcontext-get`` through a real Agent Session, and the LLM
Context Request staying out of agents' reach."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.runtime.agent_permissions import Tool
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye_core_plugins.agent.interfaces import ASK, DESCRIBE_REQUESTS, READ_BUFFER
from kelpye_core_plugins.llmcontext import LLMContextPlugin
from kelpye_core_plugins.llmcontext.interfaces import AGENT_GET
from kelpye_core_plugins.llmcontext.interfaces.models import LLMContextRequest
from tests.unit.interfaces.harness import agent, async_test, session_owner
from tests.unit.kelpye_core_plugins.llmcontext.helpers import env


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def test_the_plugin_offers_allow_for_its_tool() -> None:
    assert dict(LLMContextPlugin.agent_permissions) == {Tool(AGENT_GET): "allow"}


@pytest.mark.security
@async_test
async def test_built_for_and_gated_by_the_calling_session(tmp_path: Path) -> None:
    async with env(tmp_path, {READ_BUFFER: "prompt", "agent-attach": "prompt"}) as e:
        channel = await agent(e.api, e.d)
        owner = await session_owner(e.api, channel)
        got = payload(await channel.call(AGENT_GET, {}))
        assert set(got) == {"context", "parts", "entries"}
        [kept] = e.builder.recent(e.api.agent_sessions.of_source(owner).id)
        assert kept.id == got["context"] and kept.session.live.owner == owner and kept.question == ""
        [active] = [x for x in got["entries"] if x["reason"] == "active-view"]
        assert (active["inclusion"], active["why"]) == ("linked", "needs-ask")
        assert {"title", "uri", "reason", "inclusion", "why", "tokens"} <= set(active)
        assert any(p["type"] == "resource_link" and p["uri"] == active["uri"] for p in got["parts"])
        assert all(p["type"] in ("text", "resource", "resource_link") for p in got["parts"])


@async_test
async def test_max_tokens_lowers_the_budget(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel = await agent(e.api, e.d)
        got = payload(await channel.call(AGENT_GET, {"max_tokens": 300}))
        c = e.builder.get(got["context"])
        assert c is not None and c.budget == 300


@pytest.mark.security
@async_test
async def test_the_request_is_not_listed_or_asked_for_agents(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel = await agent(e.api, e.d)
        names = [r["name"] for r in payload(await channel.call(DESCRIBE_REQUESTS, {}))["requests"]]
        assert LLMContextRequest.name not in names
        refused = await channel.call(ASK, {"request": LLMContextRequest.name, "args": {}})
        assert refused.is_error
