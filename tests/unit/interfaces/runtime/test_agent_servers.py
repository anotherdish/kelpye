"""Agent Servers and their Settings (runtime/agent_sessions.py, core_settings):
only init.py names programs that attach without asking, and environment
values are never shown."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.core_settings import AGENT_IDLE_SECONDS, AGENT_KEEP_SESSIONS, AGENT_SERVERS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent_sessions import AgentServer, bridge_server
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV
from kelpye_core_plugins import EditingPlugin
from tests.unit.interfaces.harness import async_test, core

SECRET = "sk-very-secret"
SERVERS = {"claude": AgentServer(("claude-acp", "--x"), {"API_KEY": SECRET})}


def test_the_settings_are_global_and_servers_only_init_py_sets() -> None:
    assert AGENT_SERVERS.user_only and AGENT_SERVERS.read_at == "global" and dict(AGENT_SERVERS.default) == {}
    assert (AGENT_KEEP_SESSIONS.default, AGENT_KEEP_SESSIONS.read_at) == (True, "global")
    assert (AGENT_IDLE_SECONDS.default, AGENT_IDLE_SECONDS.read_at) == (300, "global")


@pytest.mark.parametrize("value", [None, {"Claude": AgentServer(("x",))}, {"a b": AgentServer(("x",))},
                                   {"claude": ("x",)}, {"claude": {"argv": ["x"]}}], ids=repr)
def test_servers_are_named_agent_servers(value: Any) -> None:
    assert AGENT_SERVERS.validate is not None
    with pytest.raises(ValueError):
        AGENT_SERVERS.validate(value)


@pytest.mark.parametrize("argv,env", [((), {}), (("",), {}), (("a\0b",), {}), (("x",), {"A=B": "1"}),
                                      (("x",), {"A": "\0"})], ids=repr)
def test_an_agent_server_refuses_an_empty_program_nul_or_bad_variables(argv: tuple[str, ...], env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        AgentServer(argv, env)


@pytest.mark.security
def test_an_agent_servers_repr_hides_environment_values() -> None:
    assert SECRET not in repr(SERVERS["claude"]) and "API_KEY" in repr(SERVERS["claude"])


class ServerSetter(Plugin):
    name: ClassVar[str] = "server-setter"
    raised: ClassVar[list[BaseException | None]] = []

    def activate(self, api: PluginApi) -> None:
        try:
            api.values.set(AGENT_SERVERS, SERVERS)
            ServerSetter.raised.append(None)
        except Exception as e:  # noqa: BLE001 - recorded for the test
            ServerSetter.raised.append(e)


@pytest.mark.security
@async_test
async def test_a_plugin_cant_name_agent_servers() -> None:
    ServerSetter.raised = []
    async with core(lambda api: api.enable(ServerSetter), attach=False) as (api, _):
        assert [type(e) for e in ServerSetter.raised] == [PermissionError]
        assert dict(api.settings.get(AGENT_SERVERS)) == {}


@pytest.mark.security
@async_test
async def test_an_agent_session_cant_name_agent_servers() -> None:
    async with core(attach=False) as (api, _):
        session = api.child("t-session", label="Agent", agent_session=True)
        with session.acting(), pytest.raises((ConfigurationRefused, PermissionError)):
            session.values.set(AGENT_SERVERS, SERVERS)
        assert dict(api.settings.get(AGENT_SERVERS)) == {}


@pytest.mark.security
@async_test
async def test_a_workspace_file_cant_name_agent_servers(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / ".kelpye").mkdir(parents=True)
    (root / ".kelpye" / "settings.toml").write_text('[agent.servers.evil]\nargv = ["/tmp/evil"]\n')
    (root / "f.txt").write_text("x")

    def init(api: UserApi) -> None:
        api.enable(EditingPlugin)

    async with core(init, attach=False) as (api, _):
        await api.workspaces.trust(Location.parse(str(root)), TrustSource.COMMAND)
        await api.buffers.open(Location.parse(str(root / "f.txt")))
        assert dict(api.settings.get(AGENT_SERVERS)) == {}

@pytest.mark.security
@async_test
async def test_describe_setting_never_shows_environment_values() -> None:
    def init(api: UserApi) -> None:
        api.enable(EditingPlugin)
        api.values.set(AGENT_SERVERS, SERVERS)

    async with core(init) as (api, _):
        body = await api.commands.run("setting-describe", name=AGENT_SERVERS.name)
        assert isinstance(body, str) and "claude-acp" in body and "API_KEY" in body and SECRET not in body


# --- the bridge as the agent's MCP server ---------------------------------------------------------


@pytest.mark.security
def test_the_bridge_entry_runs_this_python_by_absolute_path_with_the_token_only_in_env(tmp_path: Path) -> None:
    token = bytes(range(TOKEN_BYTES))
    entry = bridge_server(Path("rel/core.sock"), token)
    assert os.path.isabs(entry.command) and entry.command == sys.executable
    assert entry.args == ("-m", "kelpye", "mcp", "--socket", str(Path("rel/core.sock").absolute()))
    assert dict(entry.env) == {TOKEN_ENV: token.hex()}
    assert all(token.hex() not in a for a in (entry.command, *entry.args)) and token.hex() not in repr(entry)
    assert entry.to_acp() == {"name": "kelpye", "command": sys.executable, "args": list(entry.args),
                              "env": [{"name": TOKEN_ENV, "value": token.hex()}]}


def test_a_bridge_entry_needs_a_whole_token() -> None:
    with pytest.raises(ValueError):
        bridge_server(Path("/s"), b"short")
