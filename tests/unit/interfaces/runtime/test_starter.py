"""Installed Plugins aren't enabled; the starter configuration (without an
``init.py``, with ``--no-init``, as the fallback, and run by an ``init.py``), the defaults Plugins
offer, the ``*init*`` Init Report and plugins-show.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core.plugins import INIT_TEMPLATE
from kelpye.interfaces import commands
from kelpye.interfaces.commands import config_open, starter_config_save
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS, CORE_KEYS, FILE
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Glob, key_text
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.declaration import AbstractCommand
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import start_core
from kelpye.interfaces.ui.keymap import KeyBind, format_keys
from kelpye_core_plugins import BufferlinePlugin, EditingPlugin, starter
from kelpye_core_plugins.editing.interfaces.commands import buffer_save, buffers_save, undo
from kelpye_core_plugins.lsp.interfaces import CATALOGUE, LANGUAGE_SERVERS
from kelpye_core_plugins.lsp.interfaces.client import Clients, NotStarted
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.harness import permissions as rules_of
from tests.unit.interfaces.ui.ui_helpers import until

BUNDLED = {p.name for p in starter.PLUGINS}


def key_files(api: Any) -> set[str | None]:
    """The config files that bound the keys at GLOBAL Scope."""
    return {file for info in api.keys.keymaps(GLOBAL) for _, file in info.bindings}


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
async def test_the_starter_enables_bundled_plugins_and_places_every_offer_without_conflict() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        assert BUNDLED <= set(api.core.plugins.enabled())
        assert key_files(api) == {"starter.py"}
        assert not api.core.keys.unplaced()
        assert api.bind_keys(*starter.PLUGINS) == []
        assert api.core.plugins.report is not None and api.core.plugins.report.warnings == ()


@async_test
async def test_every_offered_key_names_a_registered_command_and_is_bound() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for offer in (*CORE_KEYS, *(o for p in starter.PLUGINS for o in p.keys)):
            infos = [i for s in offer.scopes for i in api.keys.keymaps(s) if (i.group, i.scope) == (offer.group, s)]
            for e in offer.entries:
                ref = e.target.command if isinstance(e, KeyBind) else e.command
                assert api.commands.get(ref.name) is not None, ref
                if isinstance(e, KeyBind):
                    assert any(kb == e for i in infos for kb, _ in i.bindings), e


@async_test
async def test_the_starter_merges_every_offered_permission() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        rules = api.settings.get(AGENT_PERMISSIONS)
        for offers in (CORE_AGENT_PERMISSIONS, *(p.agent_permissions for p in starter.PLUGINS)):
            for key, policy in offers.items():
                assert rules[key] == policy, key
        assert api.agent_permissions.decide("theme-load").policy == "deny"
        assert api.agent_permissions.decide("buffer-save").policy == "prompt"  # offered by no one


def test_the_cores_permissions_name_only_what_the_core_registers() -> None:
    assert ATTACH in CORE_AGENT_PERMISSIONS
    assert all(not isinstance(k, Glob) for k in CORE_AGENT_PERMISSIONS)


@async_test
async def test_core_permissions_are_the_cores_own() -> None:
    async with core(attach=False) as (api, _):
        names = {p.name for p in api.agent_permissions.all() if p.provenance.source == "core"} | {ATTACH.name}
        names |= {d.name for d in vars(commands).values() if isinstance(d, AbstractCommand)}  # Plugins implement these
        assert {key_text(k) for k in CORE_AGENT_PERMISSIONS} <= names


@async_test
async def test_no_init_runs_the_starter() -> None:
    c = await start_core(config_dir=None)
    try:
        assert BUNDLED <= set(c.plugins.enabled())
        assert c.plugins.starter == "--no-init"
        assert c.plugins.report is not None and "starter configuration: --no-init" in c.plugins.report.render()
        assert key_files(c) == {"starter.py"}
    finally:
        await c.close()


@async_test
async def test_without_an_init_the_starter_runs_and_nothing_is_written(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    c = await start_core(config_dir=config)
    try:
        assert not config.exists()
        assert BUNDLED <= set(c.plugins.enabled())
        assert key_files(c) == {"starter.py"}
        assert c.plugins.report is not None and c.plugins.report.ok
        assert starter_config_save.name in c.plugins.report.render()
        with pytest.raises(ValueError, match=starter_config_save.name):
            await c.plugins.user_api.commands.run(config_open.name)
    finally:
        await c.close()


@pytest.mark.security
@async_test
async def test_saving_writes_a_private_init_that_runs_the_starter(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    c = await start_core(config_dir=config)
    try:
        init = config / "init.py"
        assert await c.plugins.user_api.commands.run(starter_config_save.name) == str(init)
        assert init.read_bytes() == INIT_TEMPLATE.read_bytes()
        assert stat.S_IMODE(config.stat().st_mode) == 0o700
        assert stat.S_IMODE(init.stat().st_mode) == 0o600
        assert c.plugins.changed_since_load() == ["init.py"]  # an agent's config-reload ask names it
    finally:
        await c.close()
    c = await start_core(config_dir=config)
    try:
        assert c.plugins.starter is None  # it runs as the user's own init.py
        assert BUNDLED <= set(c.plugins.enabled())
        assert key_files(c) == {"starter.py"}  # each key names the line that bound it
        report = c.plugins.report
        assert report is not None and report.ok and report.warnings == () and report.includes_starter
        assert "init.py runs the starter configuration" in report.render()
        init.unlink()
        assert c.plugins.changed_since_load() == ["init.py"]
    finally:
        await c.close()


@pytest.mark.security
@async_test
async def test_saving_the_starter_never_overwrites_or_follows_a_symlink(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    config.mkdir()
    init, target = config / "init.py", tmp_path / "elsewhere.py"
    os.symlink(target, init)  # dangling: exists() is False
    c = await start_core(config_dir=config)
    try:
        run = c.plugins.user_api.commands.run
        with pytest.raises(ValueError, match="already exists"):
            await run(starter_config_save.name)
        assert not target.exists()
        init.unlink()
        init.write_text("mine")
        with pytest.raises(ValueError, match="already exists"):
            await run(starter_config_save.name)
        assert init.read_text() == "mine"
    finally:
        await c.close()


@async_test
async def test_saving_the_starter_needs_a_config_directory() -> None:
    c = await start_core(config_dir=None)
    try:
        with pytest.raises(ValueError, match="--no-init"):
            await c.plugins.user_api.commands.run(starter_config_save.name)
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


# --- an init.py that runs the starter ---------------------------------------------------------------


OWN_INIT = """
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins import BufferlinePlugin, starter
from kelpye_core_plugins.editing.interfaces.commands import buffer_save

def activate(api):
    starter.activate(api)
    {own}
"""


async def own_core(tmp_path: Path, own: str) -> Any:
    config = tmp_path / "kelpye"
    config.mkdir(mode=0o700)
    (config / "init.py").write_text(OWN_INIT.format(own=own))
    c = await start_core(config_dir=config)
    assert c.plugins.report is not None and c.plugins.report.ok, c.plugins.report.render()
    return c


@async_test
async def test_an_init_that_runs_the_starter_owns_only_its_own_lines(tmp_path: Path) -> None:
    c = await own_core(tmp_path, 'api.keymap.bind(KeyBind("<f7>", buffer_save))')
    try:
        assert key_files(c) == {"starter.py", "init.py"}
        [mine] = [kb for i in c.keys.keymaps(GLOBAL) for kb, file in i.bindings if file == "init.py"]
        assert mine == KeyBind("<f7>", buffer_save)
        assert c.settings.resolve(AGENT_PERMISSIONS).provenance.file == "starter.py"
    finally:
        await c.close()


@async_test
async def test_disabling_a_plugin_after_the_starter_unbinds_what_it_offered(tmp_path: Path) -> None:
    c = await own_core(tmp_path, "api.disable(BufferlinePlugin)")
    try:
        assert "bufferline" not in c.plugins.enabled()
        offered = [kb.target.command for o in BufferlinePlugin.keys for kb in o.entries if isinstance(kb, KeyBind)]
        assert offered and not [site for command in offered for site in c.keys.binds(command) if site.offered_by == "bufferline"]
        assert c.plugins.report.warnings == () and c.plugins.report.unknown_permissions == ()
    finally:
        await c.close()


@async_test
async def test_a_config_file_named_like_the_starter_isnt_the_starter(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    config.mkdir(mode=0o700)
    (config / "starter.py").write_text(
        "from kelpye_core_plugins import EditingPlugin\n\ndef activate(api):\n    api.enable(EditingPlugin)\n"
        "    api.bind_keys(EditingPlugin)\n")
    (config / "init.py").write_text(
        "from importlib.util import module_from_spec, spec_from_file_location\nfrom pathlib import Path\n\n"
        "spec = spec_from_file_location('own_starter', Path(__file__).with_name('starter.py'))\n"
        "own = module_from_spec(spec)\nspec.loader.exec_module(own)\n\ndef activate(api):\n    own.activate(api)\n")
    c = await start_core(config_dir=config)
    try:
        assert c.plugins.report is not None and c.plugins.report.ok, c.plugins.report.render()
        assert not c.plugins.report.includes_starter
        assert key_files(c) == {"starter.py"}  # its own file, shown relative to the config directory
    finally:
        await c.close()


@async_test
async def test_an_offer_replacing_one_bound_by_an_earlier_call_is_a_conflict() -> None:
    core_bind = next(e for o in CORE_KEYS if o.group is None for e in o.entries if isinstance(e, KeyBind))
    plugin = offering({}, (KeyOffer(None, KeyBind(core_bind.keys, own_thing)),))
    found: list[Any] = []

    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)
        assert api.bind_keys(EditingPlugin) == []
        api.enable(plugin)
        found.extend(api.bind_keys(plugin))

    async with core(setup, attach=False):
        assert [(c.keys, c.kept, c.dropped) for c in found] == [(core_bind.keys, "offering", "core")]


@async_test
async def test_binding_another_plugins_keys_keeps_what_init_unbound_since(tmp_path: Path) -> None:
    core_bind = next(e for o in CORE_KEYS if o.group is None for e in o.entries if isinstance(e, KeyBind))
    own = (f'api.keymap.unbind({format_keys(core_bind.keys)!r}); api.disable(BufferlinePlugin); '
           'api.enable(BufferlinePlugin); api.bind_keys(BufferlinePlugin)')
    c = await own_core(tmp_path, own)
    try:
        assert not [site for site in c.keys.binds(core_bind.target.command) if site.offered_by == "core"]
        assert [site for o in BufferlinePlugin.keys for kb in o.entries if isinstance(kb, KeyBind)
                for site in c.keys.binds(kb.target.command) if site.offered_by == "bufferline"]
    finally:
        await c.close()


# --- what a Plugin offers ------------------------------------------------------------------------


@command("own-thing")
def own_thing(ctx: CommandContext) -> None:
    """A command of the test Plugin."""


def offering(permissions: dict[str, str], keys: object = ()) -> type[Plugin]:
    class Offering(Plugin):
        name: ClassVar[str] = "offering"
        agent_permissions = MappingProxyType(rules_of(permissions))  # type: ignore[assignment]

        def activate(self, api: PluginApi) -> None:
            api.register_command(own_thing)

    Offering.keys = keys  # type: ignore[assignment]
    return Offering


@pytest.mark.security
@pytest.mark.parametrize("permissions", [
    {"buffer-save": "allow"},     # another Plugin's Command
    {"*": "allow"},               # every Permission
    {"zzz-*": "allow"},           # matches nothing of its own
    {"s*": "allow"},              # matches others' (buffer-save)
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
async def test_offered_keys_must_be_a_tuple_of_key_offers() -> None:
    plugin = offering({}, [KeyOffer(None, KeyBind("C-c j", own_thing))])
    loose = offering({}, (KeyBind("C-c j", own_thing),))

    def setup(api: UserApi) -> None:
        for bad in (plugin, loose):
            with pytest.raises(TypeError, match="keys"):
                api.enable(bad)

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


# --- plugins-show ----------------------------------------------------------------------------


@async_test
async def test_describe_plugins_lists_installed_and_enabled() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)

    async with core(setup) as (api, _):
        body = await api.commands.run("plugins-show")
        rows = body.split("\n\n")[1]
        lines = {line.split()[1]: line.split()[0] for line in rows.splitlines() if line.strip()}
        assert lines["editing"] == "enabled"
        assert lines["evil"] == "disabled"


@async_test
async def test_describe_plugins_says_init_runs_the_starter() -> None:
    async with core(starter.activate) as (api, _):
        assert "init.py, which runs the starter configuration" in (await api.commands.run("plugins-show")).splitlines()[0]
    async with core(lambda api: api.enable(EditingPlugin)) as (api, _):
        assert "starter" not in (await api.commands.run("plugins-show")).splitlines()[0]


@async_test
async def test_describe_plugins_shows_offers_and_what_holds_now() -> None:
    plugin = offering({}, (KeyOffer(FILE, KeyBind("<f7>", buffer_save), KeyBind("<f8>", buffers_save)),))

    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)
        api.enable(plugin)
        api.bind_keys(plugin)
        api.in_group(FILE).unbind("<f8>")
        api.values.update(AGENT_PERMISSIONS, {undo: "deny"})

    async with core(setup) as (api, _):
        body = await api.commands.run("plugins-show")
        editing = body[body.index("\nediting:"):]
        offered = body[body.index("\noffering:"):]
        [save] = [line for line in offered.splitlines() if " buffer-save " in line]
        assert save.split()[0] == "file" and "bound (user" in save
        [save_all] = [line for line in offered.splitlines() if " buffers-save " in line]
        assert save_all.rstrip().endswith("not bound")
        [rule] = [line for line in editing.splitlines() if line.strip().startswith("undo ")]
        assert "offers allow" in rule and "now deny" in rule
        [redo] = [line for line in editing.splitlines() if line.strip().startswith("redo ")]
        assert "now not set (decided prompt)" in redo


@async_test
async def test_describe_plugins_lists_an_enabled_plugin_without_an_entry_point() -> None:
    class Local(Plugin):
        name: ClassVar[str] = "local"

        def activate(self, api: PluginApi) -> None:
            pass

    async with core(lambda api: api.enable(Local)) as (api, _):
        body = await api.commands.run("plugins-show")
        [row] = [line for line in body.splitlines() if " local " in line]
        assert row.split()[0] == "enabled" and "Local" in row


@pytest.mark.security
@async_test
async def test_the_starter_denies_agents_the_commands_that_pick_a_preset() -> None:
    """theme-load and prettyview-preset-set write Configuration, which agents are
    refused anyway; deny says so up front rather than asking the user."""
    async with core(starter.activate, attach=False) as (api, _):
        for name in ("theme-load", "prettyview-preset-set"):
            assert api.agent_permissions.decide(name).policy == "deny", name
        assert api.agent_permissions.decide("theme-list").policy == "allow"


@pytest.mark.security
@async_test
async def test_the_starter_is_the_only_place_grammars_install_without_asking() -> None:
    from kelpye_core_plugins.syntax.interfaces import INSTALL

    assert INSTALL.default == "ask"
    async with core(starter.activate, attach=False) as (api, _):
        assert api.settings.get(INSTALL) == "auto"


# --- language servers ----------------------------------------------------------------------------

SERVER_LINE = re.compile(r"^(\s+)# (api\.in_scope\((\w+)\)\.values\.set\(LANGUAGE_SERVERS, .*\))$", re.MULTILINE)


def uncommented_init() -> ModuleType:
    """The saved ``init.py`` with every commented language-server line uncommented."""
    source = INIT_TEMPLATE.read_text()
    module = ModuleType("init_uncommented")
    module.__file__ = str(INIT_TEMPLATE)
    exec(compile(SERVER_LINE.sub(r"\1\2", source), str(INIT_TEMPLATE), "exec"), module.__dict__)  # noqa: S102
    return module


def test_the_saved_init_offers_a_line_for_every_catalogued_server() -> None:
    lines = SERVER_LINE.findall(INIT_TEMPLATE.read_text())
    named = {s for _, line, _ in lines for s in re.findall(r'"([^"]+)"', line)}
    assert named == set(CATALOGUE)


@async_test
async def test_the_saved_inits_language_server_lines_work_uncommented(tmp_path: Path) -> None:
    from kelpye_core_plugins.lang.interfaces import buffer_types

    module = uncommented_init()
    lines = SERVER_LINE.findall(INIT_TEMPLATE.read_text())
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
        body = await api.commands.run("plugins-show")
        lang = body[body.index("\nlang:"):].split("\n\n", 1)[0]
        assert "lang.format_on_save" in lang
        [types] = [line for line in lang.splitlines() if "buffer types" in line]
        assert "python" in types and "tsx" in types
        lsp = body[body.index("\nlsp:"):].split("\n\n", 1)[0]
        assert "lsp.language_servers" in lsp and "lsp-servers-show" in lsp
