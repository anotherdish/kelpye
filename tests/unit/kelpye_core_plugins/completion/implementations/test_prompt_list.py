"""The completion Plugin's candidate list highlights what the input matched."""

from __future__ import annotations

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins import starter
from tests.unit.interfaces.harness import async_test, core


@async_test
async def test_matched_characters_use_the_completion_match_face() -> None:
    async def init(api: UserApi) -> None:
        starter.activate(api)

    async with core(init) as (api, d):
        assert d is not None
        await d.press("M-x")
        await d.type("keydsc")
        client = api.active_client()
        assert client is not None
        f = next(f for f in client.layout.floats() if f.buffer.name == "*completions*")
        assert str(f.buffer.text).startswith("key-describe")
        assert d.frame is not None
        vf = d.view_frame(f.id)
        assert vf is not None
        first = vf.lines[0].runs
        bold = "".join(r.text for r in first if d.frame.styles[r.style].bold)
        assert bold == "keydsc", [(r.text, r.style) for r in first]
