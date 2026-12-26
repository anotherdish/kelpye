"""Terminals outlive the Plugin that shows them: a Reload that succeeds, one that
rolls back, and one that drops the ``terminal`` Plugin all leave the program
running, with its screen, scrollback, Buffer and place in the layout.

The bundled Plugins are imported again, as ``config-reload`` does for the user,
so Commands are run by name: a class imported here is the old load's.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.terminal import LiveTerminal, TerminalState
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.agent import AgentChannel, Json, TextContent
from kelpye.interfaces.ui.client import Core, start_core
from kelpye.interfaces.ui.view import Region, View
from tests.unit.interfaces.harness import (
    AGENT_HELLO,
    HELLO,
    Driver,
    approve,
    asked,
    async_test,
    isolate_home,
    isolate_state,
)
from tests.unit.interfaces.runtime.test_reload import reload, user_api, write
from tests.unit.interfaces.ui.ui_helpers import client, until

INIT = """
from kelpye.interfaces.core_settings import REGION
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins import ConsolePlugin, EditingPlugin, EvilPlugin, TerminalPlugin
from kelpye_core_plugins.terminal.interfaces import TERMINAL


def activate(api):
    api.enable(EditingPlugin)
    api.enable(EvilPlugin)
    api.enable(ConsolePlugin)
    api.enable(TerminalPlugin, shell=("/bin/sh",))
    api.in_scope(TERMINAL).values.set(REGION, Region.RIGHT)
    api.bind_keys(ConsolePlugin, TerminalPlugin)
"""
WITHOUT_TERMINAL = """
from kelpye_core_plugins import EditingPlugin


def activate(api):
    api.enable(EditingPlugin)
"""
BASH = shutil.which("bash")
WITH_AGENTS = INIT.replace("/bin/sh", str(BASH)) + """
    from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
    from kelpye.interfaces.runtime.agent_permissions import Glob, Tool
    from kelpye_core_plugins.terminal.interfaces import CLIPBOARD_READ
    api.values.update(AGENT_PERMISSIONS, {Glob("*"): "allow", Tool("agent-read-clipboard"): "deny"})
    api.values.set(CLIPBOARD_READ, "allow")
"""
needs_bash = pytest.mark.skipif(BASH is None, reason="bash isn't installed")
FAILING = INIT + "    raise RuntimeError('activate failed')\n"


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)
    directory = tmp_path / "config"
    directory.mkdir(mode=0o700)
    write(directory / "init.py", INIT)

    def bundled() -> dict[str, object]:
        return {n: m for n, m in sys.modules.items() if n.partition(".")[0] == "kelpye_core_plugins"}

    before = bundled()
    try:
        yield directory
    finally:  # other tests in this process hold classes of the load before
        for name in bundled():
            del sys.modules[name]
        sys.modules.update(before)  # type: ignore[arg-type]


@dataclass
class Running:
    """A shell in the right dock that has printed ``t-before``."""

    core: Core
    driver: Driver
    view: View
    pid: int

    @property
    def api(self) -> UserApi:
        return user_api(self.core)

    @property
    def outcome(self) -> str:
        return self.core.plugins.report.outcome  # type: ignore[attr-defined, no-any-return]

    def text(self) -> str:
        frame = self.driver.view_frame(self.view.id) if self.driver.frame is not None else None
        return "\n".join(self.driver.lines(self.view.id)) if frame is not None else ""

    async def shows(self, pattern: str) -> re.Match[str]:
        await until(lambda: re.search(pattern, self.text(), re.MULTILINE) is not None)
        found = re.search(pattern, self.text(), re.MULTILINE)
        assert found is not None
        return found

    def assert_kept(self) -> None:
        layout = client(self.api).layout
        assert alive(self.pid)
        assert self.view.buffer in self.api.buffers.all()
        assert self.view in layout.views() and str(layout.region_of(self.view)) == "right"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@asynccontextmanager
async def running(config: Path) -> AsyncIterator[Running]:
    c = await start_core(config_dir=config)
    driver = Driver(await c.attach(HELLO))
    try:
        assert c.plugins.report.outcome == "ok", c.plugins.report  # type: ignore[attr-defined]
        await user_api(c).commands.run("terminal-new")
        r = Running(c, driver, client(user_api(c)).view, 0)
        await driver.type("echo t-before t-pid-$$")
        await driver.press("RET")
        r.pid = int((await r.shows(r"t-before t-pid-(\d+)")).group(1))
        yield r
    finally:
        await driver.close()
        await c.close()


@async_test
async def test_a_reload_keeps_the_program_its_screen_and_its_place(config: Path) -> None:
    async with running(config) as r:
        await reload(r.core)
        assert r.outcome == "ok"
        r.assert_kept()
        await r.shows("t-before")
        assert r.view.buffer.name in r.core.plugins.report.terminals  # type: ignore[attr-defined]


@async_test
async def test_a_kept_terminal_holds_nothing_of_the_plugin_that_started_it(config: Path) -> None:
    async with running(config) as r:
        await reload(r.core)  # the fixture holds the modules of the load before
        await r.api.commands.run("terminal-new")
        await reload(r.core)
        assert len(r.api.terminals.all()) == 2
        assert [x for x in r.core.plugins.report.leaks if "terminal.implementations" in x] == []  # type: ignore[attr-defined]


@async_test
async def test_the_reloaded_plugin_types_into_the_same_program(config: Path) -> None:
    async with running(config) as r:
        await reload(r.core)
        client(r.api).layout.focus(r.view)
        await r.driver.type("echo t-after-$$")
        await r.driver.press("RET")
        await r.shows(f"t-after-{r.pid}")


@async_test
async def test_output_during_a_reload_is_not_lost(config: Path) -> None:
    async with running(config) as r:
        await r.driver.type("for i in 1 2 3 4 5 6 7 8 9; do echo t-tick-$i; sleep 0.1; done")
        await r.driver.press("RET")
        await r.shows("t-tick-1")
        await reload(r.core)
        await r.shows("t-tick-9")
        assert re.findall(r"^t-tick-(\d)", r.text(), re.MULTILINE) == list("123456789")


@async_test
async def test_a_reload_that_rolls_back_keeps_it(config: Path) -> None:
    async with running(config) as r:
        write(config / "init.py", FAILING)
        await reload(r.core)
        assert r.outcome == "rolled back"
        r.assert_kept()
        client(r.api).layout.focus(r.view)
        await r.driver.type("echo t-after-$$")
        await r.driver.press("RET")
        await r.shows(f"t-after-{r.pid}")


@async_test
async def test_it_runs_on_without_the_terminal_plugin_and_can_be_typed_in_once_it_is_back(config: Path) -> None:
    async with running(config) as r:
        write(config / "init.py", WITHOUT_TERMINAL)
        await reload(r.core)
        assert r.outcome == "ok" and "terminal" not in r.core.plugins.enabled()  # type: ignore[attr-defined]
        r.assert_kept()
        await r.shows("t-before")
        write(config / "init.py", INIT)
        await reload(r.core)
        r.assert_kept()
        client(r.api).layout.focus(r.view)
        await r.driver.type("echo t-after-$$")
        await r.driver.press("RET")
        await r.shows(f"t-after-{r.pid}")


@async_test
async def test_closing_its_buffer_after_a_reload_ends_the_program(config: Path) -> None:
    async with running(config) as r:
        await reload(r.core)
        r.assert_kept()
        r.api.buffers.close(r.view.buffer)
        await until(lambda: not alive(r.pid))


@pytest.mark.security
@async_test
async def test_the_core_exiting_ends_the_program(config: Path) -> None:
    async with running(config) as r:
        await reload(r.core)
        r.assert_kept()
        pid = r.pid
    await until(lambda: not alive(pid))


# --- what the reloaded Plugin takes up again ------------------------------------------------------


@async_test
async def test_a_terminal_being_browsed_is_still_browsed_at_the_same_place(config: Path) -> None:
    async with running(config) as r:
        await r.api.commands.run("console-browse", view=r.view)
        text, cursor = r.view.buffer.text, r.view.selections
        assert "t-before" in r.text() and r.view.embed is None
        await reload(r.core)
        assert r.view.embed is None and "normal" in {t.name for t in r.view.types}
        assert r.view.buffer.text.slice(whole(r.view)) == text.slice(whole(r.view)) and r.view.selections == cursor


def whole(view: View) -> Range:
    text = view.buffer.text
    return Range(Position(0, 0), text.clamp(Position(text.line_count, 0)))


@async_test
async def test_a_program_that_exits_during_a_reload_shows_its_end(config: Path) -> None:
    async with running(config) as r:
        await r.driver.type("sleep 0.2; exit 4")
        await r.driver.press("RET")
        await reload(r.core)
        await r.shows("the program exited with")
        await until(lambda: "normal" in {t.name for t in r.view.types})


@async_test
async def test_the_default_terminal_is_found_again_and_still_gives_way_to_a_file(config: Path, tmp_path: Path) -> None:
    path = tmp_path / "t.txt"
    path.write_text("text\n")
    async with running(config) as r:
        name = await r.api.commands.run("terminal-default")
        await reload(r.core)
        [default] = [t for t in r.api.terminals.all() if t.root is not None]
        assert default.buffer.name == name
        layout = client(r.api).layout
        [view] = [v for v in layout.views() if v.buffer is default.buffer]
        assert layout.region_of(view) is Region.MAIN
        view.show(await r.api.buffers.open(Location.parse(path.as_uri())))
        await until(lambda: any(v.buffer is default.buffer and layout.region_of(v) is Region.BOTTOM
                                for v in layout.views()))


async def attached(r: Running) -> AgentChannel:
    attach = asyncio.create_task(r.core.attach_agent(AGENT_HELLO))
    await asked(r.api, attach)
    await approve(r.driver)
    return await asyncio.wait_for(attach, 5)


ASKS_FOR_CLIPBOARD = """
import os, select, tty
tty.setraw(0)
os.write(1, b"\\x1b]52;c;?\\x07")
print("t-clip" if select.select([0], [], [], 0.5)[0] else "t-refused", end="\\r\\n", flush=True)
"""


async def ask(channel: AgentChannel, tool: str, **args: Json) -> dict[str, Json]:
    result = await channel.call(tool, args)
    first = result.content[0]
    assert not result.is_error and isinstance(first, TextContent), result
    found = json.loads(first.text)
    assert isinstance(found, dict)
    return found


def of(r: Running, name: Json) -> LiveTerminal:
    return next(t for t in r.api.terminals.all() if t.buffer.name == name)


@needs_bash
@async_test
async def test_an_agents_run_finishes_across_a_reload(config: Path) -> None:
    write(config / "init.py", WITH_AGENTS)
    async with running(config) as r:
        channel = await attached(r)
        call = asyncio.create_task(ask(channel, "agent-terminal-run", command="sleep 1; echo t-done"))
        await until(lambda: any("sleep 1" in c.command for t in r.api.terminals.all() for c in t.records))
        await reload(r.core)
        assert not call.done()
        got = await call
        assert got["status"] == "exited" and "t-done" in str(got["output"])


@needs_bash
@async_test
async def test_an_agents_own_terminal_stays_its_own_and_ends_with_it(config: Path) -> None:
    write(config / "init.py", WITH_AGENTS)
    async with running(config) as r:
        channel = await attached(r)
        first = await ask(channel, "agent-terminal-run", command="true")
        await reload(r.core)
        assert (await ask(channel, "agent-terminal-run", command="true"))["terminal"] == first["terminal"]
        t = of(r, first["terminal"])
        await channel.close()
        await until(lambda: t.state is TerminalState.ENDED)
        assert alive(r.pid)  # the user's


@needs_bash
@pytest.mark.security
@async_test
async def test_a_terminal_an_agent_drove_still_cannot_read_the_clipboard(config: Path) -> None:
    write(config / "init.py", WITH_AGENTS)
    script = config / "ask.py"
    script.write_text(ASKS_FOR_CLIPBOARD)
    ask_for_it = f"{sys.executable} {script}; stty sane"
    async with running(config) as r:
        r.driver.clipboard = "t-secret"
        await reload(r.core)
        client(r.api).layout.focus(r.view)
        await r.driver.type(ask_for_it)
        await r.driver.press("RET")
        await r.shows("^t-clip")  # terminal.clipboard_read allows the user's own, after a Reload too
        channel = await attached(r)
        mine = of(r, r.view.buffer.name)
        await ask(channel, "agent-terminal-keys-send", text="true\r", terminal=mine.buffer.name)
        assert mine.agents
        await reload(r.core)
        client(r.api).layout.focus(r.view)
        await r.driver.type(ask_for_it)
        await r.driver.press("RET")
        await r.shows("^t-refused")


@needs_bash
@async_test
async def test_a_slow_shell_start_does_not_use_up_an_agents_timeout(config: Path) -> None:
    write(config / "init.py", WITH_AGENTS)
    (Path.home() / ".bashrc").write_text("sleep 1.5\n")
    async with running(config) as r:
        channel = await attached(r)
        got = await ask(channel, "agent-terminal-run", command="echo t-x", cwd="/", timeout=1)
        assert got["status"] == "exited" and got["cwd"] == "/"
