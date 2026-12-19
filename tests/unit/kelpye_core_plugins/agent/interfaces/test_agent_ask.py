"""``agent-describe-requests`` and ``agent-ask`` (agent/interfaces): Requests
as JSON, 1-based, sanitized, never applied."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.agent import AgentChannel, TextContent, ToolResult
from kelpye_core_plugins import starter
from kelpye_core_plugins.agent.interfaces import MAX_VALUE_CHARS
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport, TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import (
    Doc,
    Hover,
    HoverDoc,
    Rename,
    ResolveCompletion,
    RunCodeAction,
)
from tests.unit.fakes.providers import FakeProvider, Slow
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core, view


def setup(api: UserApi) -> None:
    starter.activate(api)
    allow_agents(api)


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def error(result: ToolResult) -> str:
    assert result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return first.text


@asynccontextmanager
async def session(text: str = "hello world") -> AsyncIterator[tuple[UserApi, AgentChannel, Buffer]]:
    async with core(setup) as (api, d):
        assert d is not None
        b = api.buffers.create("t-ask", text=text)
        view(api).show(b)
        yield api, await agent(api, d), b


@async_test
async def test_describe_schema() -> None:
    async with session() as (api, channel, _b):
        FakeProvider(api, "fake", {Hover: None})
        got = payload(await channel.call("agent-describe-requests", {"name": "hover"}))
        [hover] = got["requests"]
        assert hover["name"] == "hover" and hover["edits"] is False and hover["doc"]
        args = hover["args"]
        assert args["type"] == "object" and args["additionalProperties"] is False
        assert args["required"] == ["position"]
        assert args["properties"]["buffer"]["type"] == "string"
        position = args["properties"]["position"]
        assert position["type"] == "array" and position["items"] == {"type": "integer", "minimum": 1}
        assert position["minItems"] == position["maxItems"] == 2
        assert "version" not in args["properties"]
        assert [(p["name"], p["rank"]) for p in hover["providers"]] == [("fake", 0)]


@async_test
async def test_excludes_acts_and_opaque() -> None:
    async with session() as (api, channel, _b):
        FakeProvider(api, "fake", {Hover: None, RunCodeAction: EditReport(outcome=EditOutcome.APPLIED),
                                   ResolveCompletion: None})
        names = [r["name"] for r in payload(await channel.call("agent-describe-requests", {}))["requests"]]
        assert "hover" in names
        assert "run-code-action" not in names  # acts
        assert "resolve-completion" not in names  # CompletionItem.data is opaque
        action = {"action": {"title": "x"}}
        assert "run-code-action" in error(await channel.call("agent-ask", {"request": "run-code-action",
                                                                          "args": action}))


@async_test
async def test_hover_json_1_based() -> None:
    async with session() as (api, channel, b):
        def hover(req: Hover) -> HoverDoc:
            assert req.buffer is b and req.position == Position(0, 2)
            text = "be\u202eware " + "x" * (MAX_VALUE_CHARS * 2)
            return HoverDoc(Doc(text), Range(Position(0, 0), Position(0, 5)))

        p = FakeProvider(api, "fake", {Hover: hover})
        FakeProvider(api, "quiet", {Hover: None})
        got = payload(await channel.call("agent-ask", {"request": "hover", "args": {"position": [1, 3]}}))
        assert len(p.asked) == 1
        [answer] = got["answers"]
        assert answer["provider"] == "fake" and answer["label"] is None and isinstance(answer["rank"], int)
        value = answer["value"]
        assert value["range"] == {"start": [1, 1], "end": [1, 6]}
        assert "\u202e" not in value["doc"]["text"] and value["doc"]["markup"] == "plain"
        assert len(json.dumps(value)) <= MAX_VALUE_CHARS + 200
        assert got["misses"] == [{"provider": "quiet", "reason": "none"}]


@async_test
async def test_bad_args_rejected() -> None:
    async with session() as (api, channel, _b):
        p = FakeProvider(api, "fake", {Hover: None})
        for args in ({"position": [0, 1]}, {"position": [1]}, {"position": "1:1"}, {}, {"position": [1, 1], "x": 1},
                     {"position": [1, 1], "buffer": "no-such-buffer"}):
            error(await channel.call("agent-ask", {"request": "hover", "args": args}))
        assert "no-such" in error(await channel.call("agent-ask", {"request": "no-such", "args": {}}))
        assert p.asked == []


@async_test
async def test_rename_returns_edit_file_unchanged() -> None:
    async with session() as (api, channel, b):
        def rename(req: Rename) -> WorkspaceEdit:
            assert req.new_name == "bye" and req.position == Position(0, 0)
            assert b.location is None
            from kelpye.interfaces.hosts.location import Location
            return WorkspaceEdit((TextFileEdit(location=Location.parse("/tmp/t-ask.txt"), version=req.version,
                                               edits=(TextEdit(Range(Position(0, 0), Position(0, 5)), "bye"),)),))

        FakeProvider(api, "fake", {Rename: rename})
        got = payload(await channel.call("agent-ask", {"request": "rename", "args": {
            "buffer": b.name, "position": [1, 1], "new_name": "bye"}}))
        [answer] = got["answers"]
        [op] = answer["value"]["operations"]
        assert op["location"] == "file:///tmp/t-ask.txt"
        assert op["edits"] == [{"range": {"start": [1, 1], "end": [1, 6]}, "text": "bye"}]
        assert str(b.text) == "hello world"


@async_test
async def test_timeout_capped() -> None:
    async with session() as (api, channel, _b):
        FakeProvider(api, "slow", {Hover: Slow(5, HoverDoc(Doc("late")))})
        error(await channel.call("agent-ask", {"request": "hover", "args": {"position": [1, 1]}, "timeout": 30}))
        got = payload(await channel.call("agent-ask", {"request": "hover", "args": {"position": [1, 1]},
                                                       "timeout": 0.05}))
        assert got["answers"] == [] and got["misses"] == [{"provider": "slow", "reason": "timeout"}]
