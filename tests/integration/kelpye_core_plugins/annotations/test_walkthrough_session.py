"""An agent's Walkthrough driven by the user through a Client session with
the starter configuration: the agent starts it, the user steps it with
``] w``, clicks a step in the outline, reads the popup, saves it with
``SPC a w s`` and stops it with ``SPC a w q``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from kelpye.interfaces.ui.agent import TextContent, ToolResult
from kelpye.interfaces.ui.client import Mouse, MouseKind
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.annotations.interfaces import AGENT_WALKTHROUGH, OUTLINE, WALKTHROUGHS_DIR
from tests.unit.interfaces.harness import agent, async_test, screen
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.annotations.helpers import env


def ok(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def step(selector: dict[str, Any], body: str, **kw: Any) -> dict[str, Any]:
    return {"selector": selector, "body": body, **kw}


@async_test
async def test_an_agents_walkthrough_end_to_end(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        channel = await agent(e.api, e.d)
        got = ok(await channel.call(AGENT_WALKTHROUGH, {"title": "How f works", "steps": [
            step({"kind": "quote", "exact": "def f", "path": "m.py"}, "Defines **f**.", label="f"),
            step({"kind": "quote", "exact": "return x", "path": "m.py"}, "Returns its argument.", label="ret"),
            step({"kind": "directory", "path": "pkg"}, "The package.", label="pkg"),
        ]}))
        assert got["current"] == 1
        await e.settle()
        shown = screen(e.d)
        assert "How f works" in shown and "Defines **f**." in shown and channel.label in shown

        await e.d.press("] w")
        await e.settle()
        assert e.view.selections.main.head == Position(1, 4) and "Returns its argument." in screen(e.d)

        outline = next(v for v in client(e.api).layout.views() if v.buffer.type.is_a(OUTLINE))
        await until(lambda: e.d.view_frame(outline.id) is not None)
        vf = e.d.view_frame(outline.id)
        assert vf is not None
        await e.d.send(Mouse(MouseKind.PRESS, vf.area.top + 4, vf.area.left + 2, button=1))  # step 3's line
        await e.settle()
        assert "The package." in screen(e.d)  # a directory's popup sits in a corner

        await e.d.press("SPC a w s")
        await e.d.type("tour")
        await e.d.press("RET")
        await until(lambda: (e.root / WALKTHROUGHS_DIR / "tour.json").exists())

        await e.d.press("SPC a w q")
        await e.settle()
        assert not any(v.buffer.type.is_a(OUTLINE) for v in client(e.api).layout.views())
        assert "How f works" not in screen(e.d)
