"""A web link in a terminal opens in the user's browser, once they agree."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.browser.interfaces.commands import browser_open
from kelpye_core_plugins.terminal.interfaces.commands import terminal_link_open
from tests.unit.interfaces.harness import async_test, core, prompted
from tests.unit.kelpye_core_plugins.terminal.interfaces.test_terminal import new_terminal, probe, ready, shows

URL = "https://example.com/t-target"


@pytest.mark.security
@pytest.mark.parametrize("agree", [True, False])
@async_test
async def test_a_web_link_runs_browser_open_only_after_a_yes(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agree: bool) -> None:
    setup, _ = probe(tmp_path, f"see {URL}\r\n".encode())
    urls: list[str] = []

    def init(api: UserApi) -> None:
        setup(api)

        async def record(inv, next):
            if inv.spec.name == browser_open.name:
                urls.append(inv.args["url"])
                return inv.args["url"]
            return await next(inv)

        api.add_middleware(record)

    async with core(init) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await shows(d, v, "t-target")
        await d.press("C-\\ C-n")
        rows = str(v.buffer.text).splitlines()
        row = next(i for i, line in enumerate(rows) if "t-target" in line)
        v.select(SelectionSet.cursor(Position(row, rows[row].index("t-target"))))
        task = asyncio.create_task(api.commands.run(terminal_link_open, view=v))
        await prompted(api)
        assert urls == []
        await d.type("y" if agree else "n")
        await d.press("RET")
        assert await asyncio.wait_for(task, 5) == (URL if agree else "") and urls == ([URL] if agree else [])
