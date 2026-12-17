"""Installed Plugins aren't enabled; system-init.py, the starter
init.py, the ``*init*`` Init Report and describe-plugins.
"""

from __future__ import annotations

import dataclasses
import os
import stat
from pathlib import Path
from typing import ClassVar

import pytest

from kelpye.interfaces.core_settings import TAB_WIDTH
from kelpye.interfaces.runtime.extension import Extension
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import start_core
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye_core_plugins import EditingPlugin, WhichKeyPlugin
from tests.unit.interfaces.harness import async_test, core
from kelpye.interfaces.ui.keymap import KeyState

NORMAL = KeyState("normal")

BUNDLED = {"editing", "evil", "which-key", "completion", "findandpick", "image"}


@async_test
async def test_bundled_plugins_are_installed_but_not_enabled() -> None:
    c = await start_core(config_dir=None, init=lambda api: None)
    try:
        assert BUNDLED <= set(c.plugins.installed())
        assert c.plugins.enabled() == []
    finally:
        await c.close()


@async_test
async def test_system_init_enables_bundled_plugins_and_binds_the_leader() -> None:
    async with core(lambda api: api.system_init(), attach=False) as (api, _):
        bound = api.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound)
        assert (bound.command, bound.file) == ("find-file", "system-init.py")  # owner: see config/test_layers.py
        bound = api.keys.resolve(parse_keys("SPC f f"), None, NORMAL)
        assert isinstance(bound, Bound)
        assert (bound.command, bound.args) == ("findandpick-files", ())
        [f] = [c for c in api.keys.describe(parse_keys("SPC"), None, NORMAL) if c.chord == parse_keys("f")[0]]
        assert f.label == "file"
        assert api.core.plugins.system_init_ran
        assert BUNDLED <= set(api.core.plugins.enabled())


@async_test
async def test_init_wins_over_system_init_and_provenance_names_the_file() -> None:
    def setup(api: UserApi) -> None:
        api.system_init()
        api.values.set(TAB_WIDTH, 2)
        api.state_keymap(NORMAL).bind(KeyBind("SPC f F", "save-buffer"))

    async with core(setup, attach=False) as (api, _):
        r = api.settings.resolve(TAB_WIDTH)
        assert (r.value, r.provenance.file) == (2, "init.py")
        bound = api.keys.resolve(parse_keys("SPC f F"), None, NORMAL)
        assert isinstance(bound, Bound) and (bound.command, bound.file) == ("save-buffer", "init.py")


@async_test
async def test_system_init_runs_once_per_load() -> None:
    def setup(api: UserApi) -> None:
        api.system_init()
        api.disable(WhichKeyPlugin)
        api.system_init()

    async with core(setup, attach=False) as (api, _):
        assert "which-key" not in api.core.plugins.enabled()


@async_test
async def test_no_init_runs_system_init() -> None:
    c = await start_core(config_dir=None)
    try:
        assert BUNDLED <= set(c.plugins.enabled())
    finally:
        await c.close()


@pytest.mark.security
@async_test
async def test_first_run_writes_a_private_starter_init(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    c = await start_core(config_dir=config)
    try:
        init = config / "init.py"
        assert "api.system_init()" in init.read_text()
        assert stat.S_IMODE(config.stat().st_mode) == 0o700
        assert stat.S_IMODE(init.stat().st_mode) == 0o600
        assert BUNDLED <= set(c.plugins.enabled())  # the starter calls system_init
        assert c.plugins.notice is not None and "starter" in c.plugins.notice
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
        assert c.plugins.system_init_ran  # fell back to the defaults
    finally:
        await c.close()


@async_test
async def test_init_py_error_is_in_the_init_report_with_the_file(tmp_path: Path) -> None:
    config = tmp_path / "kelpye"
    config.mkdir(mode=0o700)
    (config / "init.py").write_text("def activate(api):\n    api.system_init()\n    1 / 0\n")
    c = await start_core(config_dir=config)
    try:
        report = c.plugins.report_buffer
        assert report is not None and report.name == "*init*"
        assert c.plugins.report is not None and c.plugins.report.outcome == "defaults"
        text = str(report.text)
        assert "ZeroDivisionError" in text and str(config / "init.py") in text
        assert BUNDLED <= set(c.plugins.enabled())
    finally:
        await c.close()


@async_test
async def test_describe_plugins_lists_installed_and_enabled() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)

    async with core(setup) as (api, _):
        body = await api.commands.run("describe-plugins")
        lines = {line.split()[1]: line.split()[0] for line in body.splitlines()[2:] if line.strip()}
        assert lines["editing"] == "enabled"
        assert lines["evil"] == "disabled"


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


@async_test
async def test_system_init_writes_out_every_bundled_plugin_setting() -> None:
    """system-init.py is the complete default configuration: every
    Setting a bundled Plugin declares under its own name is set there, to the
    Plugin's declared default unless deliberately changed. Code-only hooks
    such as ``editing.indent_function`` are for Plugins to fill, not users.
    """
    async with core(lambda api: api.system_init(), attach=False) as (api, _):
        prefixes = tuple(f"{name}." for name in BUNDLED)
        ours = [s for s in api.core.settings.declared() if s.name.startswith(prefixes) and not s.code_only]
        assert ours
        # The Config Settings of Extensions the bundled Plugins register too
        # (e.g. findandpick's Pickers), except ``{name}.enabled``.
        extensions = [c for c in api.extension_types(Extension) if c.__module__.startswith("kelpye_core_plugins.")]
        fields = [f"{c.name}.{f.name}" for c in extensions for f in dataclasses.fields(c.Config)]
        assert "findandpick-buffers.keys" in fields
        for name in fields:
            setting = api.settings.find(name)
            assert setting is not None, name
            ours.append(setting)
        for setting in ours:
            r = api.settings.resolve(setting)
            assert r.provenance.file == "system-init.py", setting.name
            assert r.value == setting.default, setting.name


@pytest.mark.security
@async_test
async def test_system_init_denies_agents_the_commands_that_pick_a_preset() -> None:
    """load-theme and prettyview-preset write Configuration, which agents are
    refused anyway; deny says so up front rather than asking the user."""
    async with core(lambda api: api.system_init(), attach=False) as (api, _):
        for name in ("load-theme", "prettyview-preset"):
            assert api.agent_permissions.decide(name).policy == "deny", name
        assert api.agent_permissions.decide("list-themes").policy == "allow"
