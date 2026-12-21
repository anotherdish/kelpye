"""The ``lsp`` Plugin as installed and configured (lsp/interfaces/__init__.py):
its Settings and their trust policies, the server catalogue, its Commands
and Agent Tool.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from pathlib import Path

import pytest

import kelpye_core_plugins
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.core_defaults import LANG as LANG_KEYS
from kelpye.interfaces.runtime.plugin import KeyOffer
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.lang.interfaces.requests import Hover
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import (
    AGENT_LSP_SERVERS,
    ALL_SETTINGS,
    CATALOGUE,
    IDLE_SECONDS,
    LANGUAGE_SERVERS,
    LSP_RESTART,
    LSP_SERVERS,
    LSP_START,
    LSP_STOP,
    MAX_MESSAGE_BYTES,
    SERVERS,
    SETTINGS,
    TRACE,
    ServerSpec,
    Trace,
)
from kelpye_core_plugins.lsp.interfaces.client import Clients, ClientState, NotStartedReason
from tests.unit.fakes.lsp import LANG, PROGRAM, SERVER, LspHost, at, lsp_setup
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import until

STARTER = Path(kelpye_core_plugins.__file__).parent / "starter.py"


# --- values ---------------------------------------------------------------------------------------


def test_server_spec_defaults_and_language_id() -> None:
    spec = ServerSpec(("srv", "--stdio"), ("a.toml",))
    assert (spec.single_file, dict(spec.env), spec.init_options, spec.settings, spec.exclude) == (
        False, {}, {}, {}, frozenset())
    assert spec.language_id(LANG) == LANG.name
    assert ServerSpec(("srv",), language_ids={LANG.name: "x"}).language_id(LANG) == "x"


@pytest.mark.security
@pytest.mark.parametrize("kwargs", [
    {"command": ()},
    {"command": ("",)},
    {"command": ("srv\0", )},
    {"command": ("srv", "a\0b")},
    {"command": ("srv",), "env": {"": "x"}},
    {"command": ("srv",), "env": {"A=B": "x"}},
    {"command": ("srv",), "env": {"A": "x\0"}},
    {"command": ("srv",), "root_markers": ("",)},
    {"command": ("srv",), "root_markers": ("../x",)},
], ids=str)
def test_server_spec_rejects(kwargs: dict[str, object]) -> None:
    command = kwargs.pop("command")
    with pytest.raises(ValueError):
        ServerSpec(command, **kwargs)  # type: ignore[arg-type]


def test_server_spec_is_immutable() -> None:
    env = {"A": "1"}
    spec = ServerSpec(("srv",), env=env)
    env["A"] = "2"
    assert spec.env["A"] == "1"
    with pytest.raises(TypeError):
        spec.env["B"] = "3"  # type: ignore[index]


def test_catalogue() -> None:
    assert set(CATALOGUE) == {"pyright", "ruff", "rust-analyzer", "gopls", "clangd", "typescript-language-server"}
    assert all(spec.command[0] and "/" not in spec.command[0] for spec in CATALOGUE.values())
    assert SERVERS.validate is not None and SERVERS.validate(CATALOGUE) == dict(CATALOGUE)


@pytest.mark.security
def test_settings_declared_with_policies() -> None:
    assert SERVERS.code_only and SERVERS.merge and SERVERS.read_at == "global" and SERVERS.default == CATALOGUE
    assert LANGUAGE_SERVERS.read_at == "buffer" and LANGUAGE_SERVERS.workspace in (None, "trusted")
    assert SETTINGS.read_at == "directory" and SETTINGS.workspace in (None, "trusted")
    assert TRACE.default is Trace.OFF and MAX_MESSAGE_BYTES.default == 64 * 1024 * 1024
    assert IDLE_SECONDS.default == 300
    assert len({s.name for s in ALL_SETTINGS}) == len(ALL_SETTINGS) and all(
        s.name.startswith("lsp.") for s in ALL_SETTINGS)


@pytest.mark.parametrize(("setting", "value"), [
    (SERVERS, {"bad name": ServerSpec(("srv",))}),
    (SERVERS, {"a/b": ServerSpec(("srv",))}),
    (SERVERS, {"ok": {"command": ["srv"]}}),
    (LANGUAGE_SERVERS, ["has space"]),
    (LANGUAGE_SERVERS, "pyright"),
    (SETTINGS, {"pyright": 3}),
    (TRACE, "verbose"),
    (MAX_MESSAGE_BYTES, 0),
    (IDLE_SECONDS, -1),
], ids=lambda v: getattr(v, "name", None) or repr(v)[:20])
def test_settings_reject(setting: object, value: object) -> None:
    validate = setting.validate
    with pytest.raises(ValueError):
        validate(value)


# --- installed ------------------------------------------------------------------------------------


def test_entry_point_and_export() -> None:
    [ep] = [e for e in entry_points(group="kelpye.plugins") if e.name == "lsp"]
    assert ep.load() is LspPlugin is kelpye_core_plugins.LspPlugin


def test_the_starter_enables_it_but_names_no_server() -> None:
    """No server runs until the user uncomments one of the starter's lines."""
    code = [line.split("#", 1)[0] for line in STARTER.read_text().splitlines()]
    assert any("LspPlugin" in line for line in code)
    assert not any("LANGUAGE_SERVERS" in line for line in code if "import" not in line)


def test_keys_in_the_lang_keyspace() -> None:
    assert LspPlugin.keys == (KeyOffer(LANG_KEYS, KeyBind("I", LSP_SERVERS), KeyBind("R", LSP_RESTART)),)


def test_agent_permissions_allow_only_listing() -> None:
    assert dict(LspPlugin.agent_permissions) == {LSP_SERVERS: "allow", AGENT_LSP_SERVERS: "allow"}


# --- enabled --------------------------------------------------------------------------------------


@async_test
async def test_enable_provides_clients_commands_and_tool() -> None:
    async with core(lambda api: api.enable(LspPlugin), attach=False) as (api, _):
        assert isinstance(api.service(Clients), Clients)
        for name in (LSP_SERVERS, LSP_START, LSP_STOP, LSP_RESTART):
            assert api.commands.get(name) is not None, name
        assert {s.name for s in ALL_SETTINGS} <= {s.name for s in api.settings.declared()}
        assert api.describe_providers(Hover) == []  # nothing until a server runs


async def listing(api: PluginApi) -> str:
    name = await api.commands.run(LSP_SERVERS, view=view(api))
    b = api.buffers.named(name)
    assert b is not None
    return str(b.text)


@async_test
async def test_lsp_servers_lists_resolved_command_and_reasons() -> None:
    host = LspHost()
    async with core(lsp_setup(host)) as (api, _):
        b = await api.buffers.open(at("/ws/a.tl"))
        view(api).show(b)
        await until(lambda: bool(api.service(Clients).for_buffer(b)))
        text = await listing(api)
        assert SERVER in text and PROGRAM in text and "/ws" in text and ClientState.RUNNING.value in text

        scratch = api.buffers.create("scratch", text="x")
        api.at(scratch).values.set(LANGUAGE_SERVERS, (SERVER,))
        view(api).show(scratch)
        assert NotStartedReason.NO_LOCATION.value in await listing(api)


@async_test
async def test_lsp_stop_start_restart_commands() -> None:
    host = LspHost()
    async with core(lsp_setup(host)) as (api, _):
        clients = api.service(Clients)
        b = await api.buffers.open(at("/ws/a.tl"))
        view(api).show(b)
        await until(lambda: bool(clients.for_buffer(b)))
        await api.commands.run(LSP_STOP, view=view(api))
        assert clients.for_buffer(b) == [] and clients.all()[0].state is ClientState.STOPPED
        await api.commands.run(LSP_START, view=view(api))
        await until(lambda: bool(clients.for_buffer(b)))
        assert len(host.servers) == 2
        await api.commands.run(LSP_RESTART, view=view(api), server=SERVER)
        await until(lambda: len(host.servers) == 3 and bool(clients.for_buffer(b)))

