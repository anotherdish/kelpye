"""Installed Plugins aren't enabled; the starter configuration (the first
run's ``init.py``, ``--no-init`` and the fallback), the defaults Plugins
offer, the ``*init*`` Init Report and describe-plugins.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import ClassVar

import pytest

from kelpye.implementations.core.plugins import STARTER
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS, CORE_LEADER_KEYBINDS
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, TAB_WIDTH
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_permissions import ATTACH
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import start_core
from kelpye.interfaces.ui.keymap import Bound, KeyBind, KeyPrefix, key_prefix, parse_keys
from kelpye_core_plugins import EditingPlugin, starter
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL, VISUAL
from kelpye_core_plugins.lsp.interfaces import CATALOGUE, LANGUAGE_SERVERS
from kelpye_core_plugins.lsp.interfaces.client import Clients, NotStarted
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until

BUNDLED = {p.name for p in starter.PLUGINS}


@async_test
async def test_bundled_plugins_are_installed_but_not_enabled() -> None:
    c = await start_core(config_dir=None, init=lambda api: None)
    try:
        assert BUNDLED <= set(c.plugins.installed())
        assert c.plugins.enabled() == []
        assert c.plugins.starter is None
    finally:
        await c.close()


@async_test
async def test_the_starter_enables_bundled_plugins_and_binds_the_leader() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert BUNDLED <= set(api.core.plugins.enabled())
        bound = api.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound)
        assert (bound.command, bound.file) == ("find-file", "starter.py")
        [f] = [c for c in api.keys.describe(parse_keys("SPC"), None, NORMAL) if c.chord == parse_keys("f")[0]]
        assert f.label == "file"
        assert api.core.plugins.report is not None and api.core.plugins.report.warnings == ()


@async_test
async def test_the_starter_binds_every_offered_key_to_a_registered_command() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        offered = [*key_prefix("SPC", CORE_LEADER_KEYBINDS),
                   *(e for p in starter.PLUGINS for e in key_prefix("SPC", p.leader_keybinds)),
                   *(e for p in starter.PLUGINS for e in p.keybinds)]
        for e in offered:
            if isinstance(e, KeyBind):
                bound = api.keys.resolve(e.keys, None, NORMAL)
                assert isinstance(bound, Bound) and bound.command == e.command, e
                assert api.commands.get(e.command) is not None, e.command
        for e in (e for p in starter.PLUGINS for e in p.insert_keybinds):
            if isinstance(e, KeyBind):
                bound = api.keys.resolve(e.keys, None, INSERT)
                assert isinstance(bound, Bound) and bound.command == e.command, e


@async_test
async def test_the_starter_binds_offered_activity_keys_at_each_activity_only() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        offered = [(a, e) for p in starter.PLUGINS for a, entries in p.activity_keybinds.items() for e in entries]
        assert offered
        for activity, e in offered:
            if not isinstance(e, KeyBind):
                continue
            for state in (NORMAL, VISUAL):
                bound = api.keys.resolve(e.keys, activity, state)
                assert isinstance(bound, Bound) and bound.command == e.command, e
                assert bound.scope == activity.scope and bound.file == "starter.py"
            assert api.commands.get(e.command) is not None, e.command
            off = api.keys.resolve(e.keys, None, NORMAL)
            assert not (isinstance(off, Bound) and off.command == e.command), e


@async_test
async def test_starter_binds_insert_keybinds(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin = offering({})
    plugin.insert_keybinds = (KeyBind("C-c C-x", "own-thing"),)  # type: ignore[misc]
    monkeypatch.setattr(starter, "PLUGINS", (*starter.PLUGINS, plugin))
    async with core(starter.activate, attach=False) as (api, _):
        bound = api.keys.resolve(parse_keys("C-c C-x"), None, INSERT)
        assert isinstance(bound, Bound) and (bound.command, bound.file) == ("own-thing", "starter.py")
        normal = api.keys.resolve(parse_keys("C-c C-x"), None, NORMAL)
        assert not (isinstance(normal, Bound) and normal.command == "own-thing")


@async_test
async def test_the_starter_merges_every_offered_permission() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        rules = api.settings.get(AGENT_PERMISSIONS)
        for offers in (CORE_AGENT_PERMISSIONS, *(p.agent_permissions for p in starter.PLUGINS)):
            for key, policy in offers.items():
                assert rules[key] == policy, key
        assert api.agent_permissions.decide("load-theme").policy == "deny"
        assert api.agent_permissions.decide("save-buffer").policy == "prompt"  # offered by no one


def test_the_cores_permissions_name_only_what_the_core_registers() -> None:
    assert ATTACH.name in CORE_AGENT_PERMISSIONS
    assert all(not k.endswith("*") for k in CORE_AGENT_PERMISSIONS)


@async_test
async def test_core_permissions_are_registered_by_the_core() -> None:
    async with core(attach=False) as (api, _):
        names = {p.name for p in api.agent_permissions.all() if p.provenance.source == "core"} | {ATTACH.name}
        assert set(CORE_AGENT_PERMISSIONS) <= names


@async_test
async def test_init_wins_over_the_starter_and_provenance_names_the_file() -> None:
    def setup(api: UserApi) -> None:
        starter.activate(api)
        api.values.set(TAB_WIDTH, 2)
        api.state_keymap(NORMAL).bind(KeyBind("SPC f F", "save-buffer"))

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(TAB_WIDTH)
        assert r.value == 2
        bound = api.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound) and bound.command == "save-buffer"


@async_test
async def test_no_init_runs_the_starter() -> None:
    c = await start_core(config_dir=None)
    try:
        assert BUNDLED <= set(c.plugins.enabled())
        assert c.plugins.starter == "--no-init"
        assert c.plugins.report is not None and "starter configuration: --no-init" in c.plugins.report.render()
        bound = c.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound) and bound.file == "starter.py"
    finally:
        await c.close()


@pytest.mark.security
@async_test
async def test_first_run_writes_the_starter_as_a_private_init(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    c = await start_core(config_dir=config)
    try:
        init = config / "init.py"
        assert init.read_bytes() == STARTER.read_bytes()
        assert stat.S_IMODE(config.stat().st_mode) == 0o700
        assert stat.S_IMODE(init.stat().st_mode) == 0o600
        assert BUNDLED <= set(c.plugins.enabled())
        assert c.plugins.starter is None  # it runs as the user's own init.py
        bound = c.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound) and bound.file == "init.py"
        assert any("starter" in n.text for n in c.notifications.history())
    finally:
        await c.close()


@pytest.mark.security
@async_test
async def test_starter_never_overwrites_or_follows_a_symlink(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    config.mkdir()
    target = tmp_path / "elsewhere.py"
    os.symlink(target, config / "init.py")  # dangling: exists() is False
    c = await start_core(config_dir=config)
    try:
        assert not target.exists()
        assert c.plugins.starter is not None and "no init.py" in c.plugins.starter
    finally:
        await c.close()


@async_test
async def test_init_py_error_falls_back_to_the_starter(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    config.mkdir(mode=0o700)
    (config / "init.py").write_text("def activate(api):\n    1 / 0\n")
    c = await start_core(config_dir=config)
    try:
        report = c.plugins.report_buffer
        assert report is not None and report.name == "*init*"
        assert c.plugins.report is not None and c.plugins.report.outcome == "starter"
        text = str(report.text)
        assert "ZeroDivisionError" in text and str(config / "init.py") in text
        assert "starter configuration: init.py failed" in text
        assert BUNDLED <= set(c.plugins.enabled())
    finally:
        await c.close()


# --- what a Plugin offers ------------------------------------------------------------------------


@command("own-thing")
def own_thing(ctx: CommandContext) -> None:
    """A command of the test Plugin."""


def offering(permissions: dict[str, str], keybinds: object = ()) -> type[Plugin]:
    class Offering(Plugin):
        name: ClassVar[str] = "offering"
        agent_permissions = MappingProxyType(permissions)  # type: ignore[assignment]

        def activate(self, api: PluginApi) -> None:
            api.register_command(own_thing)

    Offering.keybinds = keybinds  # type: ignore[assignment]
    return Offering


@pytest.mark.security
@pytest.mark.parametrize("permissions", [
    {"save-buffer": "allow"},     # another Plugin's Command
    {"*": "allow"},               # every Permission
    {"zzz-*": "allow"},           # matches nothing of its own
    {"s*": "allow"},              # matches others' (save-buffer)
    {"ghost": "allow"},           # not registered at all
], ids=str)
@async_test
async def test_a_plugin_offering_rules_for_permissions_it_doesnt_register_fails_to_enable(
        permissions: dict[str, str]) -> None:
    plugin = offering(permissions)

    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)
        with pytest.raises(ValueError, match="agent_permissions"):
            api.enable(plugin)

    async with core(setup, attach=False) as (api, _):
        assert "offering" not in api.core.plugins.enabled()
        assert api.commands.get("own-thing") is None


@async_test
async def test_a_plugin_offers_rules_for_its_own_permissions() -> None:
    plugin = offering({"own-thing": "allow", "own-t*": "prompt"})
    async with core(lambda api: api.enable(plugin), attach=False) as (api, _):
        assert "offering" in api.core.plugins.enabled()
        assert api.agent_permissions.decide("own-thing").policy == "prompt"  # offered, never applied


@async_test
async def test_offered_keybinds_must_be_a_tuple_of_entries() -> None:
    plugin = offering({}, ["b j"])
    inserting = offering({})
    inserting.insert_keybinds = ["C-n"]  # type: ignore[assignment,misc]

    def setup(api: UserApi) -> None:
        with pytest.raises(TypeError, match="keybinds"):
            api.enable(plugin)
        with pytest.raises(TypeError, match="insert_keybinds"):
            api.enable(inserting)

    async with core(setup, attach=False) as (api, _):
        assert "offering" not in api.core.plugins.enabled()


@async_test
async def test_a_later_permission_under_an_earlier_pattern_is_warned_about() -> None:
    plugin = offering({"own-*": "allow"})

    @command("own-other")
    def own_other(ctx: CommandContext) -> None:
        """Someone else's."""

    class Later(Plugin):
        name: ClassVar[str] = "later"

        def activate(self, api: PluginApi) -> None:
            api.register_command(own_other)

    def setup(api: UserApi) -> None:
        api.enable(plugin)
        api.enable(Later)

    async with core(setup, attach=False) as (api, _):
        report = api.core.plugins.report
        assert report is not None
        assert any(p == "offering" and "own-other" in m for p, m in report.warnings)


# --- describe-plugins ----------------------------------------------------------------------------


@async_test
async def test_describe_plugins_lists_installed_and_enabled() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)

    async with core(setup) as (api, _):
        body = await api.commands.run("describe-plugins")
        rows = body.split("\n\n")[1]
        lines = {line.split()[1]: line.split()[0] for line in rows.splitlines() if line.strip()}
        assert lines["editing"] == "enabled"
        assert lines["evil"] == "disabled"


@async_test
async def test_describe_plugins_shows_offers_and_what_holds_now() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)
        api.keymap.bind(*key_prefix("SPC", [KeyPrefix("f", "file"), KeyBind("f s", "save-buffer")]))
        api.values.update(AGENT_PERMISSIONS, {"undo": "deny"})

    async with core(setup) as (api, _):
        body = await api.commands.run("describe-plugins")
        editing = body[body.index("\nediting:"):]
        [save] = [line for line in editing.splitlines() if " save-buffer " in line]
        assert "SPC f s in every state (user" in save
        [find] = [line for line in editing.splitlines() if " find-file " in line]
        assert find.rstrip().endswith("not bound")
        [undo] = [line for line in editing.splitlines() if line.strip().startswith("undo ")]
        assert "offers allow" in undo and "now deny" in undo
        [redo] = [line for line in editing.splitlines() if line.strip().startswith("redo ")]
        assert "now not set (decided prompt)" in redo


@async_test
async def test_describe_plugins_lists_an_enabled_plugin_without_an_entry_point() -> None:
    class Local(Plugin):
        name: ClassVar[str] = "local"

        def activate(self, api: PluginApi) -> None:
            pass

    async with core(lambda api: api.enable(Local)) as (api, _):
        body = await api.commands.run("describe-plugins")
        [row] = [line for line in body.splitlines() if " local " in line]
        assert row.split()[0] == "enabled" and "Local" in row


@pytest.mark.security
@async_test
async def test_the_starter_denies_agents_the_commands_that_pick_a_preset() -> None:
    """load-theme and prettyview-preset write Configuration, which agents are
    refused anyway; deny says so up front rather than asking the user."""
    async with core(starter.activate, attach=False) as (api, _):
        for name in ("load-theme", "prettyview-preset"):
            assert api.agent_permissions.decide(name).policy == "deny", name
        assert api.agent_permissions.decide("list-themes").policy == "allow"


@pytest.mark.security
@async_test
async def test_the_starter_is_the_only_place_grammars_install_without_asking() -> None:
    from kelpye_core_plugins.syntax.interfaces import INSTALL

    assert INSTALL.default == "ask"
    async with core(starter.activate, attach=False) as (api, _):
        assert api.settings.get(INSTALL) == "auto"


# --- language servers ----------------------------------------------------------------------------

SERVER_LINE = re.compile(r"^(\s+)# (api\.at\((\w+)\)\.values\.set\(LANGUAGE_SERVERS, .*\))$", re.MULTILINE)


def uncommented_starter() -> ModuleType:
    """The starter with every commented language-server line uncommented."""
    source = Path(starter.__file__).read_text()
    module = ModuleType("starter_uncommented")
    module.__file__ = starter.__file__
    exec(compile(SERVER_LINE.sub(r"\1\2", source), starter.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def test_the_starter_offers_a_line_for_every_catalogued_server() -> None:
    lines = SERVER_LINE.findall(Path(starter.__file__).read_text())
    named = {s for _, line, _ in lines for s in re.findall(r'"([^"]+)"', line)}
    assert named == set(CATALOGUE)


@async_test
async def test_the_starters_language_server_lines_work_uncommented(tmp_path: Path) -> None:
    from kelpye_core_plugins.lang.interfaces import buffer_types

    module = uncommented_starter()
    lines = SERVER_LINE.findall(Path(starter.__file__).read_text())
    async with core(module.activate, attach=False) as (api, _):
        clients = api.service(Clients)
        for _, line, name in lines:
            t = getattr(buffer_types, name)
            path = tmp_path / f"a{buffer_types.FILES[t][0].removeprefix('*')}"
            path.write_text("")
            b = await api.buffers.open(Location.parse(path.as_uri()))
            assert b.type == t, line
            servers = tuple(re.findall(r'"([^"]+)"', line))
            assert api.settings.get(LANGUAGE_SERVERS, b) == servers
            # Nothing starts: tmp_path is untrusted and no Client is attached to ask in.
            await until(lambda b=b, s=servers: len(clients.explain(b)) == len(s))
            assert tuple(e.server for e in clients.explain(b)) == servers
            assert all(isinstance(e, NotStarted) for e in clients.explain(b))


@async_test
async def test_describe_plugins_lists_each_plugins_settings_and_buffer_types() -> None:
    async with core(starter.activate) as (api, _):
        body = await api.commands.run("describe-plugins")
        lang = body[body.index("\nlang:"):].split("\n\n", 1)[0]
        assert "lang.format_on_save" in lang
        [types] = [line for line in lang.splitlines() if "buffer types" in line]
        assert "python" in types and "tsx" in types
        lsp = body[body.index("\nlsp:"):].split("\n\n", 1)[0]
        assert "l I" in lsp and "lsp.language_servers" in lsp and "lsp-servers" in lsp
