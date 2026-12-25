"""``ConsoleStart`` and the Setting ``console.start``."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.events import ConfigFileLoaded
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins import ConsolePlugin
from kelpye_core_plugins.console.interfaces import START, ConsoleStart, StartIn
from tests.unit.interfaces.harness import HELLO, async_test, core, isolate_state, logged
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def at(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def project(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / ".git").mkdir(parents=True)
    (root / "f.txt").write_text("x\n", encoding="utf-8")
    return root


@pytest.mark.parametrize("start, effective", [(None, True), (StartIn.EFFECTIVE, True), (StartIn.CURRENT, False)])
@async_test
async def test_a_console_starts_where_the_setting_says(tmp_path: Path, start: StartIn | None, effective: bool) -> None:
    current, other = project(tmp_path, "one"), project(tmp_path, "two")

    def setup(api: UserApi) -> None:
        api.enable(ConsolePlugin)
        if start is not None:
            api.values.set(START, start)

    async with core(setup, hello=replace(HELLO, cwd=str(current))) as (api, _):
        view = client(api).view
        view.show(await api.buffers.open(at(other / "f.txt")))
        starts = api.service(ConsoleStart)
        assert await starts.root(view) == at(other if effective else current)
        assert await starts.root(None) == at(current)  # unattended: never where the user happens to look


@async_test
async def test_from_a_prompt_the_buffer_behind_it_counts(tmp_path: Path) -> None:
    current, other = project(tmp_path, "one"), project(tmp_path, "two")
    async with core(lambda api: api.enable(ConsolePlugin), hello=replace(HELLO, cwd=str(current))) as (api, d):
        assert d is not None
        client(api).view.show(await api.buffers.open(at(other / "f.txt")))
        asked = asyncio.ensure_future(client(api).prompt.confirm("t? "))
        await until(lambda: client(api).view.prompt)
        assert await api.service(ConsoleStart).root(client(api).view) == at(other)
        await d.press("C-g")
        await asyncio.gather(asked, return_exceptions=True)


@pytest.mark.security
@async_test
async def test_a_trusted_workspaces_config_cant_set_it(tmp_path: Path) -> None:
    root = project(tmp_path, "one")
    (root / ".kelpye").mkdir()
    (root / ".kelpye" / "settings.toml").write_text('"console.start" = "current"\n', encoding="utf-8")
    async with core(lambda api: api.enable(ConsolePlugin)) as (api, _):
        await api.workspaces.trust(at(root), TrustSource.COMMAND)
        await api.buffers.open(at(root / "f.txt"))
        loaded = [r.event for r in logged(api, ConfigFileLoaded)]
        assert loaded and all("console.start" in e.ignored for e in loaded)
