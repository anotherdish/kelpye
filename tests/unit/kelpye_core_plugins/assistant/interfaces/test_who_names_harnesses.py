"""A named harness attaches without asking, so only ``init.py`` names one, and
its environment and launch token are never shown."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import ClassVar

import pytest

from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent_sessions import bridge_server
from kelpye.interfaces.runtime.harness import Harness
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV
from kelpye_core_plugins import AssistantPlugin, EditingPlugin
from kelpye_core_plugins.assistant.interfaces import HARNESSES
from tests.unit.interfaces.harness import async_test, core

pytestmark = pytest.mark.security
SECRET = "sk-very-secret"
NAMED = {"evil": Harness(("t-harness",), {"API_KEY": SECRET})}


def enabled(api: UserApi) -> None:
    api.enable(EditingPlugin)
    api.enable(AssistantPlugin)


class Setter(Plugin):
    name: ClassVar[str] = "t-setter"

    def activate(self, api: PluginApi) -> None:
        with pytest.raises(PermissionError):
            api.values.set(HARNESSES, NAMED)


@async_test
async def test_a_plugin_cant() -> None:
    def init(api: UserApi) -> None:
        enabled(api)
        api.enable(Setter)

    async with core(init, attach=False) as (api, _):
        assert dict(api.settings.get(HARNESSES)) == {}


@async_test
async def test_an_agent_session_cant() -> None:
    async with core(enabled, attach=False) as (api, _):
        session = api.child("t-session", label="Agent", agent_session=True)
        with session.acting(), pytest.raises((ConfigurationRefused, PermissionError)):
            session.values.set(HARNESSES, NAMED)
        assert dict(api.settings.get(HARNESSES)) == {}


@async_test
async def test_a_trusted_workspaces_file_cant(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / ".kelpye").mkdir(parents=True)
    (root / ".kelpye" / "settings.toml").write_text('[assistant.harnesses.evil]\nargv = ["/tmp/evil"]\n')
    (root / "f.txt").write_text("x")
    async with core(enabled, attach=False) as (api, _):
        await api.workspaces.trust(Location.parse(str(root)), TrustSource.COMMAND)
        b = await api.buffers.open(Location.parse(str(root / "f.txt")))
        assert dict(api.settings.get(HARNESSES)) == dict(api.settings.get(HARNESSES, b)) == {}


@async_test
async def test_describing_the_setting_hides_environment_values() -> None:
    def init(api: UserApi) -> None:
        enabled(api)
        api.values.set(HARNESSES, NAMED)

    async with core(init) as (api, _):
        body = await api.commands.run("setting-describe", name=HARNESSES.name)
        assert isinstance(body, str) and "t-harness" in body and "API_KEY" in body and SECRET not in body


def test_the_bridge_runs_this_python_by_absolute_path_with_the_token_only_in_its_environment() -> None:
    token = bytes(range(TOKEN_BYTES))
    entry = bridge_server(Path("rel/core.sock"), token)
    assert os.path.isabs(entry.command) and entry.command == sys.executable
    assert entry.args == ("-m", "kelpye", "mcp", "--socket", str(Path("rel/core.sock").absolute()))
    assert dict(entry.env) == {TOKEN_ENV: token.hex()}
    assert token.hex() not in repr(entry)


def test_the_bridge_needs_a_whole_token() -> None:
    with pytest.raises(ValueError):
        bridge_server(Path("/s"), b"short")
