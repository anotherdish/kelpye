"""The bundled ``image`` Plugin, driven by an Agent Session the way an agent
uses it: describe ``image-show`` and run it with ``path``; its View gets ``q``.
"""

from __future__ import annotations


import json
import tempfile
from pathlib import Path
from typing import Any

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye_core_plugins.image.interfaces.commands import image_show
from tests import own_init
from tests.unit.interfaces.harness import agent, allow_agents, async_test, core
from tests.unit.interfaces.ui.test_read_embed import PNG


def setup(api: UserApi) -> None:
    own_init.activate(api)
    allow_agents(api, image_show)


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


@async_test
async def test_an_agent_sees_and_passes_show_image_arguments() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        channel = await agent(api, d)
        schema = payload(await channel.call("agent-command-describe", {"command": "image-show"}))["input_schema"]
        assert schema["properties"] == {
            "path": {"type": "string"}, "where": {"type": "string"}, "side": {"type": "string"}}
        assert "required" not in schema  # path left out is asked on the Client

        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "t.png"
            png.write_bytes(PNG)
            got = payload(await channel.call("agent-command-run", {"command": "image-show", "args": {"path": str(png)}}))
            assert got["outcome"] == "completed", got

        state = payload(await channel.call("agent-state-get", {}))
        assert "Agent Session" not in (state["clients"][0].get("echo") or "")
        image = next(v for v in api.clients()[0].layout.floats() if v.buffer.name == "*image: t.png*")
        q = api.keys.resolve(parse_keys("q"), image, image.key_state)
        assert isinstance(q, Bound) and (q.command, q.scope) == ("view-close", SPECIAL.scope)
