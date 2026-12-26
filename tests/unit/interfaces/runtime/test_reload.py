"""Interface contract for ``config-reload`` and the ``*init*`` Init Report
(runtime/plugin.py ``UserApi``/``Plugin``, implementations/core/builtins.py).

A Plugin here is a package in a temporary directory on ``sys.path`` with a
``kelpye.plugins`` entry point (``importlib.metadata.entry_points`` is
replaced to list only it), enabled by an ``init.py`` in a temporary config
directory, as an installed Plugin is.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import os
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.commands import init_report_close
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.core_settings import TAB_WIDTH
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.ui.client import Core, start_core
from kelpye.interfaces.ui.keymap import Key, KeyBind, Unbound, format_keys, parse_keys
from kelpye_core_plugins import EvilPlugin
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    approve,
    async_test,
    cmd,
    core,
    deny,
    editing,
    file,
    view,
)
from tests.unit.interfaces.runtime.test_plugin import plugin, reads_its_setting_on_cancel
from tests.unit.interfaces.runtime.trace_harness import named

PLUGIN = '''
from dataclasses import dataclass
from typing import ClassVar

from kelpye.interfaces.config.scope import BufferScope
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from tplug.helper import VERSION
{imports}


class Ext(Extension):
    name: ClassVar[str] = "tplug-ext"

    @dataclass(frozen=True)
    class Config:
        pass

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        pass


class TPlugin(Plugin):
    name: ClassVar[str] = "tplug"

    def activate(self, api: PluginApi) -> None:
        {fail}

        @command("tplug-version")
        def version() -> str:
            return VERSION

        api.register_command(version)
        api.register_extension(Ext)
        api.add_rule(ActivationRule("tplug-x", Ext, BufferScope, lambda b: b.name.startswith("x")))
        api.buffers.create("*tplug*")
'''

INIT = '''
from kelpye.interfaces.core_settings import TAB_WIDTH
from tplug import TPlugin


def activate(api):
    api.enable(TPlugin)
    api.values.set(TAB_WIDTH, {tab})
'''


def write(path: Path, text: str) -> None:
    """Write ``path`` with a later mtime than before, so a cached bytecode
    file of the old source isn't taken for the new one."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text, encoding="utf-8")
    later = max(time.time_ns(), before + 2_000_000_000)
    os.utime(path, ns=(later, later))


def plugin_source(*, fail: bool = False, imports: str = "") -> str:
    return PLUGIN.format(fail="raise RuntimeError('activate failed')" if fail else "pass", imports=imports)


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.site = tmp_path / "site"
        self.package = self.site / "tplug"
        self.config = tmp_path / "config"
        self.package.mkdir(parents=True)
        self.config.mkdir(mode=0o700)
        write(self.package / "__init__.py", plugin_source())
        write(self.package / "helper.py", 'VERSION = "v1"\n')
        write(self.config / "init.py", INIT.format(tab=2))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    s = Setup(tmp_path)
    monkeypatch.syspath_prepend(str(s.site))
    ep = importlib.metadata.EntryPoint(name="tplug", value="tplug:TPlugin", group="kelpye.plugins")
    real = importlib.metadata.entry_points

    def entry_points(**kw: Any) -> Any:
        return importlib.metadata.EntryPoints([ep]) if kw.get("group") == "kelpye.plugins" else real(**kw)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)
    try:
        yield s
    finally:
        for name in [n for n in sys.modules if n == "tplug" or n.startswith(("tplug.", "tlib_"))]:
            del sys.modules[name]


@pytest.fixture
def no_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    """No installed Plugins, so a Reload imports no package again."""
    real = importlib.metadata.entry_points

    def entry_points(**kw: Any) -> Any:
        return importlib.metadata.EntryPoints([]) if kw.get("group") == "kelpye.plugins" else real(**kw)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)


@asynccontextmanager
async def started(s: Setup, *, attach: bool = False) -> AsyncIterator[tuple[Core, Driver | None]]:
    c = await start_core(config_dir=s.config)
    driver = Driver(await c.attach(HELLO)) if attach else None
    try:
        yield c, driver
    finally:
        if driver is not None:
            await driver.close()
        await c.close()


def user_api(c: Core) -> UserApi:
    return c.plugins.user_api  # type: ignore[attr-defined, no-any-return]


async def reload(c: Core) -> str:
    return await user_api(c).commands.run("config-reload")  # type: ignore[no-any-return]


async def until(predicate: Any) -> None:
    while not predicate():
        await asyncio.sleep(0.001)


# --- the files take effect ------------------------------------------------------------


@async_test
async def test_an_edited_plugin_takes_effect_and_its_file_is_listed(setup: Setup) -> None:
    async with started(setup) as (c, _):
        assert await user_api(c).commands.run("tplug-version") == "v1"
        write(setup.package / "helper.py", 'VERSION = "v2"\n')
        text = await reload(c)
        assert await user_api(c).commands.run("tplug-version") == "v2"
        report = c.plugins.report  # type: ignore[attr-defined]
        assert report.outcome == "ok" and report.kind == "reload"
        assert report.changed == (setup.package / "helper.py",)
        assert "tplug" in report.plugins
        assert str(setup.package / "helper.py") in text and "Asked by user" in text


@async_test
async def test_an_edited_init_applies_and_runtime_settings_and_bindings_are_discarded(setup: Setup) -> None:
    async with started(setup) as (c, _):
        api = user_api(c)
        assert api.settings.get(TAB_WIDTH) == 2
        api.values.set(TAB_WIDTH, 7)
        api.keymap.bind(KeyBind("C-c z", cmd("tplug-version")))
        write(setup.config / "init.py", INIT.format(tab=3))
        await reload(c)
        api = user_api(c)
        r = api.settings.resolve(TAB_WIDTH)
        assert (r.value, r.provenance.file) == (3, "init.py")
        assert isinstance(api.keys.resolve(parse_keys("C-c z"), None), Unbound)
        assert setup.config / "init.py" in c.plugins.report.changed  # type: ignore[attr-defined]


@async_test
async def test_file_buffers_and_views_survive_and_what_plugins_owned_is_rebuilt(setup: Setup, tmp_path: Path) -> None:
    async with started(setup, attach=True) as (c, _):
        api = user_api(c)
        client = api.active_client()
        assert client is not None
        buffer = await api.buffers.open(file(tmp_path, "x.txt", "hello\n"))
        tree = client.view
        tree.show(buffer)
        [old_owned] = [b for b in api.buffers.all() if b.name == "*tplug*"]
        assert any(name == "tplug-ext" for name, _, _ in api.extensions(buffer))
        await reload(c)
        api = user_api(c)
        assert buffer in api.buffers.all() and tree.buffer is buffer
        assert tree in client.layout.views()
        assert old_owned not in api.buffers.all()
        assert [b.name for b in api.buffers.all() if b.name == "*tplug*"] == ["*tplug*"]
        assert any(name == "tplug-ext" for name, _, _ in api.extensions(buffer))


# --- failures ---------------------------------------------------------------------------


@async_test
async def test_code_that_fails_to_import_tears_nothing_down(setup: Setup) -> None:
    async with started(setup) as (c, _):
        user, module, helper = c.plugins.user, sys.modules["tplug"], sys.modules["tplug.helper"]  # type: ignore[attr-defined]
        write(setup.package / "helper.py", "VERSION = (\n")
        text = await reload(c)
        report = c.plugins.report  # type: ignore[attr-defined]
        assert report.outcome == "unchanged"
        assert "SyntaxError" in text and "config-reload" in text
        assert c.plugins.user is user  # type: ignore[attr-defined]
        assert sys.modules["tplug"] is module and sys.modules["tplug.helper"] is helper
        assert await user_api(c).commands.run("tplug-version") == "v1"
        assert report.changed == (setup.package / "helper.py",)


@async_test
async def test_a_failing_activate_rolls_back_to_the_previous_configuration(setup: Setup) -> None:
    async with started(setup) as (c, _):
        module, helper = sys.modules["tplug"], sys.modules["tplug.helper"]
        old_class = module.TPlugin
        write(setup.package / "helper.py", 'VERSION = "v2"\n')
        write(setup.package / "__init__.py", plugin_source(fail=True))
        text = await reload(c)
        report = c.plugins.report  # type: ignore[attr-defined]
        assert report.outcome == "rolled back" and "activate failed" in text and "rolled back" in text
        assert sys.modules["tplug"] is module and sys.modules["tplug.helper"] is helper
        assert module.helper is helper  # the parent package's attribute too
        assert c.plugins.describe("tplug").endswith("TPlugin")  # type: ignore[attr-defined]
        assert c.plugins._enabled["tplug"][0] is old_class  # type: ignore[attr-defined]
        assert await user_api(c).commands.run("tplug-version") == "v1"
        assert user_api(c).settings.get(TAB_WIDTH) == 2


@async_test
async def test_a_startup_failure_is_fixed_with_reload_config(setup: Setup) -> None:
    write(setup.config / "init.py", "def activate(api):\n    raise RuntimeError('broken init')\n")
    async with started(setup, attach=True) as (c, _):
        report = c.plugins.report  # type: ignore[attr-defined]
        assert report.kind == "startup" and report.outcome == "starter"
        buffer = c.plugins.report_buffer  # type: ignore[attr-defined]
        assert view(user_api(c)).buffer is buffer  # shown to the first Client
        text = str(buffer.text)
        assert "broken init" in text and "run config-reload" in text
        write(setup.config / "init.py", INIT.format(tab=4))
        await reload(c)
        assert c.plugins.report.outcome == "ok"  # type: ignore[attr-defined]
        assert "tplug" in c.plugins.enabled()  # type: ignore[attr-defined]
        assert user_api(c).settings.get(TAB_WIDTH) == 4


# --- agents -------------------------------------------------------------------------------


def _agent_setup(api: UserApi) -> None:
    editing(api)


async def _ask(api: UserApi, agent: Any = None) -> asyncio.Task[Any]:
    agent = agent or api.child("agent", label="Agent", agent_session=True)
    with agent.acting():
        task = asyncio.create_task(api.commands.run("config-reload"))
    client = api.active_client()
    assert client is not None
    await until(lambda: client.prompt.active is not None or task.done())
    return task


@pytest.mark.security
@async_test
async def test_an_agent_reloads_once_the_user_allows_it(no_plugins: None) -> None:
    async with core(_agent_setup) as (api, driver):
        assert driver is not None
        api.profile.start()
        task = await _ask(api)
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        assert client.prompt.active.label.startswith("Allow Agent config-reload")
        await approve(driver)
        text = await task
        assert "Asked by user:agent, approved by user" in text
        report = api.core.plugins.report
        assert (report.asked_by, report.approved_by, report.outcome) == ("user:agent", "user", "ok")
        [span] = named(api, "reload")
        assert dict(span.attrs)["kelpye.reload.asked_by"] == "user:agent"
        assert dict(span.attrs)["kelpye.reload.approved_by"] == "user"


@pytest.mark.security
@async_test
async def test_an_agent_is_refused_when_the_user_says_no(no_plugins: None) -> None:
    async with core(_agent_setup) as (api, driver):
        assert driver is not None
        user = api.core.plugins.user
        task = await _ask(api)
        await deny(driver)  # "no" is selected first
        with pytest.raises(ConfigurationRefused):
            await task
        assert api.core.plugins.user is user and api.core.plugins.report.kind == "startup"


@pytest.mark.security
@async_test
async def test_an_unattended_agent_run_is_refused_without_asking(no_plugins: None) -> None:
    async with core(_agent_setup) as (api, _):
        agent = api.child("agent", label="Agent", agent_session=True)
        with agent.acting(), pytest.raises(ConfigurationRefused):
            await api.commands.run("config-reload", unattended=True)
        client = api.active_client()
        assert client is not None and client.prompt.active is None


@pytest.mark.security
@async_test
async def test_fed_keys_and_agent_calls_cant_answer_the_approval(no_plugins: None) -> None:
    async with core(_agent_setup) as (api, driver):
        assert driver is not None
        agent = api.child("agent", label="Agent", agent_session=True)
        task = await _ask(api, agent)
        client = api.active_client()
        assert client is not None
        with agent.acting():
            await client.keyboard.feed("y RET")
        assert client.prompt.active is not None and not task.done()
        assert client.prompt.active.selected == 0  # still "no"
        with agent.acting():
            client.prompt.select(1)  # an agent's calls on a USER prompt do nothing
            client.prompt.accept()
        assert client.prompt.active is not None and not task.done()
        assert client.prompt.active.selected == 0
        await driver.press("C-g")
        with pytest.raises(ConfigurationRefused):
            await task


# --- what a Plugin keeps -----------------------------------------------------------------


@dataclass
class Keeper:
    """A Plugin that counts its loads in what it keeps. ``want``: whether
    ``init.py`` enables it; ``fail``: how often ``init.py`` still fails."""

    want: bool = True
    fail: int = 0
    save: Callable[[], bytes] | None = None
    got: list[bytes | None] = field(default_factory=list)
    apis: list[PluginApi] = field(default_factory=list)

    def init(self, api: UserApi) -> None:
        if self.want:
            api.enable(plugin("keeper", self.activate))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("no")

    def activate(self, api: PluginApi) -> None:
        self.apis.append(api)
        n = len(self.apis)
        self.got.append(api.keep(self.save or (lambda: str(n).encode())))


@async_test
async def test_a_plugin_gets_what_its_last_load_kept(no_plugins: None) -> None:
    k = Keeper()
    async with core(k.init) as (api, _):
        for _ in range(2):
            await reload(api.core)
        assert k.got == [None, b"1", b"2"]


@async_test
async def test_a_rolled_back_plugin_gets_its_own_and_not_the_failed_loads(no_plugins: None) -> None:
    k = Keeper()
    async with core(k.init) as (api, _):
        k.fail = 1
        await reload(api.core)
        assert api.core.plugins.report.outcome == "rolled back" and k.got == [None, b"1", b"1"]


@async_test
async def test_one_left_out_finds_it_when_a_later_reload_enables_it(no_plugins: None) -> None:
    k = Keeper()
    async with core(k.init) as (api, _):
        k.want = False
        await reload(api.core)
        await reload(api.core)
        k.want = True
        await reload(api.core)
        assert k.got == [None, b"1"]


@pytest.mark.parametrize("save", [lambda: 1 / 0, lambda: "text"])
@async_test
async def test_one_that_cant_save_is_reported_and_the_reload_goes_on(no_plugins: None, save: Any) -> None:
    k = Keeper(save=save)
    async with core(k.init) as (api, _):
        await reload(api.core)
        assert api.core.plugins.report.outcome == "ok" and k.got == [None, None]
        assert any("couldn't save" in n.text for n in api.notifications.history())


@pytest.mark.security
@async_test
async def test_only_a_plugins_own_activate_may_keep(no_plugins: None) -> None:
    k = Keeper()
    async with core(k.init) as (api, _):
        for other in (api, k.apis[0]):
            with pytest.raises(RuntimeError, match="activate"):
                other.keep(lambda: b"")
        twice = plugin("twice", lambda a: (a.keep(lambda: b""), a.keep(lambda: b"")))
        with pytest.raises(RuntimeError, match="once"):
            api.enable(twice)


# --- input and re-entry -------------------------------------------------------------------


def _slow_setup(gate: asyncio.Event, version: list[int]) -> Any:
    async def setup(api: UserApi) -> None:
        editing(api)
        version[0] += 1
        n = version[0]
        if n > 1:
            await gate.wait()

        @command("t-which")
        def which() -> None:
            seen.append(n)

        api.register_command(which)
        api.keymap.bind(KeyBind("C-c k", which))

    seen: list[int] = []
    setup.seen = seen  # type: ignore[attr-defined]
    return setup


@async_test
async def test_a_second_reload_while_one_runs_raises(no_plugins: None) -> None:
    gate = asyncio.Event()
    async with core(_slow_setup(gate, [0])) as (api, _):
        first = asyncio.create_task(api.commands.run("config-reload"))
        await until(lambda: api.core.plugins.reloading)
        with pytest.raises(RuntimeError):
            await api.commands.run("config-reload")
        gate.set()
        await first
        assert api.core.plugins.report.outcome == "ok"


@async_test
async def test_a_reload_cancels_plugin_tasks_while_the_plugin_is_loaded(no_plugins: None) -> None:
    seen: list[int] = []
    p = reads_its_setting_on_cancel(seen)
    loads: list[UserApi] = []

    def init(api: UserApi) -> None:  # the reloaded configuration no longer enables it
        loads.append(api)
        if len(loads) == 1:
            api.enable(p)

    async with core(init) as (api, _):
        await api.commands.run("config-reload")
        assert seen == [7] and api.core.plugins.report.outcome == "ok"


@async_test
async def test_a_key_typed_during_a_reload_runs_after_it_with_the_new_bindings(no_plugins: None) -> None:
    gate = asyncio.Event()
    setup = _slow_setup(gate, [0])
    async with core(setup) as (api, driver):
        assert driver is not None
        await driver.press("C-c k")
        assert setup.seen == [1]
        task = asyncio.create_task(api.commands.run("config-reload"))
        await until(lambda: api.core.plugins.reloading)
        seq = 0
        for chord in parse_keys("C-c k"):
            seq = await driver.session.send(Key(chord, None))
        await asyncio.sleep(0.01)
        assert setup.seen == [1]  # waiting for the Reload
        gate.set()
        await task
        await driver.settle(seq)
        assert setup.seen == [1, 2]


# --- what is left over --------------------------------------------------------------------


@async_test
async def test_objects_still_referenced_after_a_reload_are_reported(setup: Setup) -> None:
    async with started(setup) as (c, _):
        kept = sys.modules["tplug"]
        text = await reload(c)
        assert "module tplug" in c.plugins.report.leaks  # type: ignore[attr-defined]
        assert "Still referenced" in text and sys.modules["tplug"] is not kept


@async_test
async def test_a_changed_library_is_reported_as_needing_a_restart(setup: Setup, tmp_path: Path) -> None:
    lib = f"tlib_{abs(hash(tmp_path)) % 10**8}"
    write(setup.site / f"{lib}.py", "X = 1\n")
    write(setup.package / "__init__.py", plugin_source(imports=f"import {lib}"))
    async with started(setup) as (c, _):
        write(setup.site / f"{lib}.py", "X = 22\n")
        text = await reload(c)
        report = c.plugins.report  # type: ignore[attr-defined]
        assert report.restart == (setup.site / f"{lib}.py",)
        assert "only a restart" in text
        assert sys.modules[lib].X == 1  # not imported again


# --- the Init Report ----------------------------------------------------------------------


@async_test
async def test_the_report_takes_focus_and_its_key_closes_it_with_evil_enabled() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EvilPlugin)
        raise RuntimeError("shown at startup")

    async with core(setup) as (api, driver):
        assert driver is not None
        client = api.active_client()
        assert client is not None
        report = api.core.plugins.report_buffer
        [float_view] = [v for v in client.layout.floats() if v.buffer is report]  # toasts may float too
        assert client.view is float_view
        assert "evil" in api.core.plugins.enabled()
        [close, *_] = api.keys.where_is(init_report_close, float_view)
        await driver.press(format_keys(close))
        assert [v for v in client.layout.floats() if v.buffer is report] == []
        assert client.view in client.layout.views()  # back in the tree (the bufferline's bar never takes focus)


@async_test
async def test_a_reload_shows_the_report_rewritten_in_place_and_c_g_closes_it(no_plugins: None) -> None:
    async with core(editing) as (api, driver):
        assert driver is not None
        client = api.active_client()
        assert client is not None
        tree = client.view
        report = api.core.plugins.report_buffer
        assert report is not None and client.layout.floats() == []  # startup went well: not shown
        before = str(report.text)
        await api.commands.run("config-reload")
        assert api.core.plugins.report_buffer is report and str(report.text) != before
        assert "kelpye reload: loaded" in str(report.text)
        assert not report.undo()
        assert client.view.buffer is report
        await driver.press("C-g")
        assert client.layout.floats() == [] and client.view is tree


@async_test
async def test_the_reload_spans(no_plugins: None) -> None:
    async with core() as (api, _):
        api.profile.start()
        await api.commands.run("config-reload")
        [root] = named(api, "reload")
        children = {r.name for r in api.profile.tree(root.id)}
        assert {"reload.load", "reload.teardown", "reload.activate"} <= children
        assert dict(root.attrs)["kelpye.reload.asked_by"] == "user"


DECLS = '''
from kelpye.interfaces.runtime.declaration import abstract_command
@abstract_command("tplug-go")
def go(count: int = 1) -> str:
    """Go."""
    ...
'''
PLUG = '''
from typing import ClassVar
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin
from kelpye.interfaces.ui.keymap import KeyBind
from tplug.commands import go
class TPlugin(Plugin):
    name: ClassVar[str] = "tplug"
    keys = (KeyOffer(None, KeyBind("C-t", go)),)
    def activate(self, api) -> None:
        @implements(go)
        def impl(count: int) -> str:
            return f"go {count}"
        api.register_command(impl)
'''
GO_INIT = '''from kelpye.interfaces.ui.keymap import KeyBind
from tplug import TPlugin
from tplug.commands import go

def activate(api):
    api.enable(TPlugin)
    api.bind_keys(TPlugin)
    api.keymap.bind(
        KeyBind("C-u", go),
        KeyBind("C-v", go.with_args(%s)),
    )
'''


@async_test
async def test_a_reload_renews_declarations_and_reports_a_wrong_bind_at_its_line(setup: Setup) -> None:
    write(setup.package / "commands.py", DECLS)
    write(setup.package / "__init__.py", PLUG)
    write(setup.config / "init.py", GO_INIT % "count=2")
    async with started(setup, attach=True) as (c, d):
        assert d is not None
        old = sys.modules["tplug.commands"].go
        await d.press("C-v")
        await reload(c)
        new = sys.modules["tplug.commands"].go
        assert new is not old and new == old
        assert await user_api(c).commands.run(old.with_args(count=4)) == "go 4"
        [offered] = [b for b in user_api(c).keys.binds(new) if b.offered_by == "tplug"]
        assert offered.file is not None and offered.line == 7  # init.py's bind_keys
        del old, new
        await d.press("C-v")
        await reload(c)
        assert c.plugins.report is not None and not list(c.plugins.report.leaks)
        write(setup.config / "init.py", GO_INIT % "cuont=2")
        await reload(c)
        report = c.plugins.report.render()
        assert "cuont" in report and "line 10" in report
