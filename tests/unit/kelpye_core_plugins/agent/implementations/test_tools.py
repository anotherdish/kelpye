"""The built-in Agent Tools beyond the plugins/agent.py contract tests:
result shapes, ranges and refusals, embeds, and the Event Feed tools.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
from typing import Annotated, Any

from kelpye.interfaces.runtime.agent_permissions import Tool
from kelpye.interfaces.core_settings import DOCK_LEFT_SIZE
from kelpye.interfaces.runtime.command import Ask, command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import AgentChannel, ImageContent, Peer, TextContent, ToolResult
from kelpye.interfaces.ui.embed import Asset, EmbedContent, EmbedKind, Image, Page, Screencast, Terminal
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.prompt import PromptCancelled
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins.agent.interfaces import command_schema
from tests import own_init
from tests.unit.interfaces.harness import HELLO, WIRE, Driver, agent, allow_agents, async_test, core, register, view
from tests.unit.interfaces.ui.test_read_embed import PNG
from tests.unit.interfaces.ui.ui_helpers import client, until

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals


def setup(api: UserApi) -> None:
    own_init.activate(api)
    allow_agents(api, Tool("agent-read-clipboard"))

    def t_add(a: int, b: int = 0) -> int:
        """Add two numbers.

        Second paragraph."""
        return a + b

    def t_login(user: str, password: Annotated[str, Ask("Password: ", secret=True)]) -> None: ...

    def t_quit() -> None:
        raise PromptCancelled()

    t_add = register(api, t_add, "t-add")
    register(api, t_login, "t-login")
    register(api, t_quit, "t-quit")
    register(api, command("t--click", internal=True)(lambda: None))
    api.keymap.bind(KeyBind("<f5> a", t_add.with_args(a=1)))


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


async def attached(api: UserApi, d: Driver | None, **kw: Any) -> AgentChannel:
    assert d is not None
    return await agent(api, d, **kw)


@async_test
async def test_every_result_carries_the_newest_feed_cursor() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        api.buffers.create("t-new")
        newest = payload(await channel.call("agent-events-read", {}))["cursor"]
        assert newest > 0
        for tool, args in (("agent-state-get", {}), ("agent-commands-list", {"query": "t-"}), ("agent-read-clipboard", {})):
            assert payload(await channel.call(tool, args))["cursor"] >= newest


@async_test
async def test_get_state_describes_clients_views_buffers_targets_and_its_own_peer() -> None:
    async with core(setup) as (api, d):
        cwd = os.getcwd() if WIRE else "/tmp/me"
        channel = await attached(api, d, peer=Peer(os.getpid(), cwd=cwd))
        b = api.buffers.create("t-state", text="one\ntwo")
        v = view(api)
        v.show(b)
        got = payload(await channel.call("agent-state-get", {"view": v.id}))
        assert got["view"] == v.id and got["client"] == got["clients"][0]["id"]
        c = got["clients"][0]
        assert c["active"] is True and c["focus"] == v.id
        main = c["layout"]["main"]
        assert main["mode"] == "split-v" and main["children"][-1] == {"view": v.id}  # under the bufferline
        assert main["flex"] == [{"grow": 0.0, "shrink": 0.0, "basis": {"cells": 1}},
                                {"grow": 1.0, "shrink": 1.0, "basis": {"cells": 0}}]
        assert c["layout"]["docks"] == []
        shown = next(x for x in c["views"] if x["id"] == v.id)
        assert shown["region"] == "main" and shown["buffer"] == b.id and shown["selections"]["selections"] == [{"anchor": [1, 1], "head": [1, 1]}]
        assert {"id": b.id, "name": "t-state", "location": None, "type": "text", "modified": False, "read_only": False,
                "lines": 2, "workspace": None} in got["buffers"]
        [me] = got["agent_sessions"]
        assert me["you"] is True and me["label"] == channel.label and me["peer"]["cwd"] == cwd


@async_test
async def test_get_state_lists_each_dock_with_its_size_shown_flag_and_tree() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        layout = client(api).layout
        panel = layout.open(api.buffers.create("t-panel"), region=Region.LEFT, focus=False)
        layout.set_dock_shown(Region.LEFT, False)
        c = payload(await channel.call("agent-state-get", {}))["clients"][0]
        assert c["layout"]["docks"] == [{"region": "left", "size": DOCK_LEFT_SIZE.default, "shown": False,
                                         "tree": {"mode": "split-v", "focused": 0, "zoomed": False,
                                                  "children": [{"view": panel.id}],
                                                  "flex": [{"grow": 1.0, "shrink": 1.0, "basis": {"cells": 0}}]}}]
        assert next(x for x in c["views"] if x["id"] == panel.id)["region"] == "left"


@async_test
async def test_get_screen_renders_the_newest_frame_as_text() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        v = view(api)
        v.show(api.buffers.create("t-screen", text="hello agent"))
        await until(lambda: d.frame is not None and "hello agent" in "\n".join(d.lines(v.id)))
        got = payload(await channel.call("agent-screen-get", {}))
        assert f'[view {v.id}] buffer "t-screen"' in got["screen"] and "hello agent" in got["screen"]
        assert "embeds" not in got


@async_test
async def test_get_screen_with_embeds_attaches_images_and_text_alternatives() -> None:
    async with core(setup, hello=EMBEDS) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        v = view(api)
        v.set_embed(api.embed(Image(PNG, "image/png", "a dot")))
        await until(lambda: d.frame is not None and any(vf.embeds for vf in d.frame.views))
        result = await channel.call("agent-screen-get", {"embeds": True})
        [entry] = payload(result)["embeds"]
        assert entry["view"] == v.id and entry["kind"] == "image" and entry["alt"] == "a dot" and entry["image"] == 0
        assert result.content[1] == ImageContent(PNG, "image/png")


@async_test
async def test_state_names_each_kind_of_embed() -> None:
    contents: dict[EmbedKind, EmbedContent] = {
        EmbedKind.IMAGE: Image(PNG, "image/png", "a dot"),
        EmbedKind.PAGE: Page({"index.html": Asset(b"", "text/html")}, "a page"),
        EmbedKind.SCREENCAST: Screencast("a cast"),
        EmbedKind.TERMINAL: Terminal("a terminal"),
    }
    assert contents.keys() == set(EmbedKind)
    async with core(setup, hello=EMBEDS) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        v = view(api)
        for kind, content in contents.items():
            embed = api.embed(content)  # type: ignore[call-overload]
            v.set_embed(embed)
            got = payload(await channel.call("agent-state-get", {"view": v.id}))
            shown = [x["embed"] for x in got["clients"][0]["views"] if x["id"] == v.id]
            assert shown == [{"id": embed.id, "kind": kind.value}]


@async_test
async def test_read_embed_finds_the_view_and_returns_the_image() -> None:
    async with core(setup, hello=EMBEDS) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        embed = api.embed(Image(PNG, "image/png", "a dot"))
        view(api).set_embed(embed)
        await until(lambda: d.frame is not None and any(vf.embeds for vf in d.frame.views))
        result = await channel.call("agent-embed-read", {"embed": embed.id})
        got = payload(result)
        assert (got["kind"], got["owner"], got["alt"], got["view"]) == ("image", "user", "a dot", view(api).id)
        assert result.content[1] == ImageContent(PNG, "image/png")
        assert "isn't placed" in error(await channel.call("agent-embed-read", {"embed": "nope"}))


@async_test
async def test_read_buffer_reads_a_one_based_inclusive_range() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        b = api.buffers.create("t-read", text="a\nb‮\nc\nd")
        got = payload(await channel.call("agent-buffer-read", {"buffer": b.id, "start_line": 2, "end_line": 3}))
        assert (got["text"], got["start"], got["end"], got["total"], got["truncated"]) == ("b‮\nc", 2, 3, 4, False)
        assert payload(await channel.call("agent-buffer-read", {"buffer": "t-read", "end_line": 99}))["end"] == 4
        assert "past the last line" in error(await channel.call("agent-buffer-read", {"buffer": b.id, "start_line": 5}))
        assert "no Buffer" in error(await channel.call("agent-buffer-read", {"buffer": "t-none"}))


@async_test
async def test_list_and_describe_commands() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        listed = payload(await channel.call("agent-commands-list", {"query": "ADD TWO"}))["commands"]
        assert listed == [{"name": "t-add", "doc": "Add two numbers.", "keys": ["<f5> a"], "policy": "allow"}]
        got = payload(await channel.call("agent-command-describe", {"command": "t-add"}))
        spec = api.commands.get("t-add")
        assert spec is not None
        assert got["input_schema"] == command_schema(spec) and got["doc"].endswith("Second paragraph.")
        assert got["keys"] == ["<f5> a"] and got["provenance"]["source"] == "user"
        assert got["permission"] == {"policy": "allow", "key": "t-*", "file": "init.py"}
        assert "no command" in error(await channel.call("agent-command-describe", {"command": "t-none"}))


@async_test
async def test_run_command_refuses_arguments_outside_the_command_schema() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        for args in ({"a": "1"}, {"a": 1, "c": 2}, {"b": 2}):
            error(await channel.call("agent-command-run", {"command": "t-add", "args": args}))
        assert "password" in error(await channel.call(
            "agent-command-run", {"command": "t-login", "args": {"user": "u", "password": "p"}}))
        assert "no command" in error(await channel.call("agent-command-run", {"command": "t-none"}))


@async_test
async def test_run_command_reports_a_cancelled_run_and_logs_it_in_the_feed() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-command-run", {"command": "t-quit"}))
        assert got["outcome"] == "cancelled"
        events = payload(await channel.call("agent-events-read", {}))["events"]
        invoked = [e for e in events if e["type"] == "CommandInvoked" and "t-quit" in e["summary"]]
        assert invoked and invoked[0]["source"].startswith("core:agent-")


@async_test
async def test_wait_events_returns_at_the_timeout_or_the_first_new_record() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        cursor = payload(await channel.call("agent-events-read", {}))["cursor"]
        got = payload(await channel.call("agent-events-wait", {"since": cursor, "timeout": 0.05}))
        assert got["events"] == [] and got["cursor"] == cursor
        asyncio.get_running_loop().call_later(0.05, lambda: api.buffers.create("t-wake"))
        got = payload(await channel.call("agent-events-wait", {"since": cursor, "timeout": 5}))
        assert any(e["type"] == "BufferCreated" for e in got["events"])


@async_test
async def test_send_keys_refuses_bad_notation() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        error(await channel.call("agent-keys-send", {"keys": "<F5>"}))


@async_test
async def test_internal_commands_are_listed_only_when_asked_for() -> None:
    async with core(setup) as (api, d):
        channel = await attached(api, d)
        names = [c["name"] for c in payload(await channel.call("agent-commands-list", {"query": "t-"}))["commands"]]
        assert "t-add" in names and "t--click" not in names
        listed = payload(await channel.call("agent-commands-list", {"query": "t--", "internal": True}))["commands"]
        assert [(c["name"], c["internal"]) for c in listed] == [("t--click", True)]
        assert payload(await channel.call("agent-command-describe", {"command": "t--click"}))["internal"] is True
