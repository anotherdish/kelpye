"""The bundled ``terminal`` Plugin (kelpye_core_plugins/terminal/interfaces): terminal
Buffers on a real local Host, their Key States, copy mode, lifetime, the
policy over what programs send, and the terminal Agent Tools.

Every test runs ``own_init`` (for evil, the SPC leader, editing's
``buffer-kill`` and the agent Plugin) and then enables ``TerminalPlugin``
with the test's Settings. Programs are real: ``/bin/sh``, ``bash`` where
shell integration matters, and ``PROBE``, a Python program that puts its
terminal in raw mode, writes what it is given and logs every byte it reads,
so tests can see exactly what reached the program.
"""

from __future__ import annotations


import asyncio
import base64
import dataclasses
import json
import os
import re
import shutil
import socket
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye.interfaces.runtime.agent_permissions import Glob, Tool
from kelpye.interfaces.config.scope import directory
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, HOSTS, REGION, VIEW_TITLE
from kelpye.interfaces.hosts.host import Host
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye_core_plugins.console.interfaces import START, StartIn
from kelpye_core_plugins.evil.interfaces import NORMAL, VISUAL
from kelpye.interfaces.runtime.terminal import CommandRecord, MAX_CLIPBOARD_BYTES, MAX_TITLE
from kelpye_core_plugins.terminal.interfaces import (
    AGENT_HISTORY,
    AGENT_READ_SCREEN,
    AGENT_RUN,
    AGENT_SEND_KEYS,
    CLIPBOARD_READ,
    CLIPBOARD_WRITE,
    ENV,
    OPEN_FILE_IN,
    PLUGIN,
    SCROLLBACK_LINES,
    SETTINGS,
    SHELL,
    SHELL_INTEGRATION,
    AGENT_OUTPUT_MAX,
    TERMINAL,
)
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import AgentChannel, JsonObject, TextContent, ToolResult
from kelpye.interfaces.ui.client import Clipboard, Mouse, MouseKind
from kelpye.interfaces.ui.embed import Terminal
from kelpye.interfaces.ui.keymap import Bound, Mod, parse_keys
from kelpye.interfaces.ui.view import AtCenter, Direction, Leaf, Mode, Region, View
from kelpye_core_plugins.terminal.interfaces.commands import (
    terminal__input,
    terminal_copy,
    terminal_default,
    terminal_link_open,
    terminal_new,
    terminal_paste,
    terminal_restart,
)
from tests import own_init
from tests.unit.fakes.hosts import FakeHost, FakePty
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    agent,
    allow_agents,
    async_test,
    core,
    deny,
    isolate_home,
    isolate_state,
    prompted,
    workspace,
)
from tests.unit.interfaces.ui.ui_helpers import client, until


class _Remote(FakeHost):
    @property
    def id(self) -> HostId:
        return HostId("t-remote")


WAIT = 5.0  # seconds any one condition may take; the whole test has harness.TIMEOUT
WIDE = dataclasses.replace(HELLO, width=240)
"""A Client wide enough that an echoed temporary path never wraps, however
deep pytest (or pytest-xdist's per-worker directories) puts ``tmp_path``."""
BASH = shutil.which("bash")
KILL_SHELL = "kill -KILL $$"
"""Ends a shell so that its terminal stays; one that exits closes."""
needs_bash = pytest.mark.skipif(BASH is None, reason="bash isn't installed")

PROBE = r"""
import os, sys, tty
log, arg = sys.argv[1], sys.argv[2]
out = open(arg[1:], "rb").read() if arg.startswith("@") else bytes.fromhex(arg)
tty.setraw(0)
os.write(1, out + b"t-ready\r\n")
fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
while True:
    data = os.read(0, 4096)
    if not data:
        break
    os.write(fd, data)
"""
"""A program that writes ``argv[2]`` (hex, or ``@path`` of a file), then
``t-ready``, then logs every byte it reads to ``argv[1]``."""


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    isolate_home(monkeypatch, tmp_path)  # shell integration and dotfiles: never the developer's own
    return isolate_state(monkeypatch, tmp_path)


# --- setup ------------------------------------------------------------------------------------


def terminal_plugin() -> type[Plugin]:
    """The bundled Plugin class, as ``init.py`` imports it. Imported here so
    each test fails on its own until it exists."""
    from kelpye_core_plugins import TerminalPlugin  # type: ignore[attr-defined]

    return TerminalPlugin  # type: ignore[no-any-return]


def with_terminal(
    *, agents: bool = False, then: Callable[[UserApi], None] | None = None, **config: Any
) -> Callable[[UserApi], None]:
    """``own_init``, then ``TerminalPlugin`` with ``config``. With
    ``agents``, ``agent.permissions`` allows the Agent Tools (``allow_agents``)
    and the terminal Commands their keys run. ``then`` runs last, still as
    the user's config code."""
    cls = terminal_plugin()

    def init(api: UserApi) -> None:
        own_init.activate(api)
        api.enable(cls, **config)
        if agents:
            allow_agents(api)
            api.values.update(AGENT_PERMISSIONS, {Glob("terminal-*"): "allow"})
        if then is not None:
            then(api)

    return init


def sh(**config: Any) -> Callable[[UserApi], None]:
    return with_terminal(shell=("/bin/sh",), **config)


def probe(tmp_path: Path, out: bytes = b"", **config: Any) -> tuple[Callable[[UserApi], None], Path]:
    """A setup whose ``terminal.shell`` is ``PROBE`` writing ``out``, and the
    file its input is logged to."""
    script = tmp_path / "probe.py"
    script.write_text(PROBE, encoding="utf-8")
    log = tmp_path / "probe.log"
    log.write_bytes(b"")
    arg = out.hex()
    if len(arg) > 64 * 1024:  # past what one argv string may hold
        data = tmp_path / "probe.out"
        data.write_bytes(out)
        arg = f"@{data}"
    return with_terminal(shell=(sys.executable, str(script), str(log), arg), **config), log


async def new_terminal(api: PluginApi, **args: Any) -> tuple[str, View]:
    """Run ``terminal-new`` and return the Buffer name and the active View,
    which shows it."""
    name = await api.commands.run(terminal_new.with_args(**args))
    assert isinstance(name, str)
    v = client(api).view
    assert v.buffer.name == name
    return name, v


def lines(d: Driver, v: View) -> list[str]:
    """The View's lines in the newest Frame, without the spaces a terminal
    screen is padded with; none while it isn't drawn."""
    if d.frame is None or d.view_frame(v.id) is None:
        return []
    return [line.rstrip(" ") for line in d.lines(v.id)]


async def shows(d: Driver, v: View, pattern: str, *, timeout: float = WAIT) -> re.Match[str]:
    """Wait until the View draws a line matching ``pattern``; the match."""
    found: list[re.Match[str]] = []

    def check() -> bool:
        for line in lines(d, v):
            m = re.search(pattern, line)
            if m is not None:
                found.append(m)
                return True
        return False

    await until(check, timeout=timeout)
    return found[0]


async def command(d: Driver, text: str) -> None:
    """Type ``text`` and RET, as the user at a shell prompt."""
    await d.type(text)
    await d.press("RET")


async def shell_pid(d: Driver, v: View) -> int:
    """The pid of the shell in the terminal View ``v``."""
    await command(d, "echo t-pid-$$")
    return int((await shows(d, v, r"t-pid-(\d+)")).group(1))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def logged_input(log: Path, data: bytes, *, timeout: float = WAIT) -> None:
    """Wait until the probe has read ``data``."""
    await until(lambda: data in log.read_bytes(), timeout=timeout)


async def ready(d: Driver, v: View) -> None:
    await shows(d, v, "t-ready")


def buffer_named(api: PluginApi, name: str) -> Buffer | None:
    return next((b for b in api.buffers.all() if b.name == name), None)


def title(api: PluginApi, v: View) -> str:
    """The View's title as the core draws it (``ui.view_title``)."""
    draw = api.settings.get(VIEW_TITLE, v)
    if draw is None:
        return v.buffer.name
    return "".join(run.text for run in draw(v))


def prompt_text(api: PluginApi) -> str:
    """The active prompt's label, owner label and candidates."""
    active = client(api).prompt.active
    assert active is not None, "no prompt"
    parts = [active.label, active.owner_label or ""]
    parts += [f"{c.label} {c.detail}" for c in active.candidates]
    return "\n".join(parts)


def answer(api: PluginApi, label: str) -> None:
    """Accept the active prompt's candidate labelled ``label``."""
    prompt = client(api).prompt
    active = prompt.active
    assert active is not None, "no prompt"
    labels = [c.label for c in active.candidates]
    assert label in labels, labels
    prompt.select(labels.index(label))
    prompt.accept()


async def finish(task: asyncio.Task[Any]) -> None:
    """Wait for a command run, ignoring how it ended."""
    try:
        await asyncio.wait_for(task, WAIT)
    except asyncio.TimeoutError:
        raise
    except Exception:
        pass


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    return await agent(api, d)


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


def text_of(result: ToolResult) -> str:
    return "\n".join(c.text for c in result.content if isinstance(c, TextContent))


def records(got: Any) -> list[dict[str, Any]]:
    """``agent-terminal-history-get``'s ``{"records": [...]}``."""
    assert isinstance(got, dict) and set(got) == {"records", "untrusted"} and got["untrusted"] is True, got
    found = got["records"]
    assert isinstance(found, list), got
    return found


def osc52(text: str) -> bytes:
    return b"\x1b]52;c;" + base64.b64encode(text.encode()) + b"\x07"


def osc2(text: str) -> bytes:
    return b"\x1b]2;" + text.encode() + b"\x07"


def osc7(path: Path | str) -> bytes:
    return f"\x1b]7;file://{path}\x07".encode()


def suffix(cwd: str, who: str = "you") -> str:
    """The part of a terminal View's title kelpye writes."""
    return f"{LOCAL}:{cwd} · {who}"


# --- plugin, bindings and Key States -----------------------------------------------------------


@async_test
async def test_enabling_terminal_enables_console_first() -> None:
    cls = terminal_plugin()
    async with core(lambda api: api.enable(cls)) as (api, _):
        assert "console" in {p.name for p in cls.requires}
        assert api.commands.get(terminal_new.name) is not None


@async_test
async def test_spc_o_t_opens_a_terminal_from_normal_state() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        v = client(api).view
        assert NORMAL in v.types
        await d.press("SPC o t")
        await until(lambda: client(api).view.buffer.type == TERMINAL)
        assert LIVE_INPUT in client(api).view.types


@async_test
async def test_every_other_key_in_terminal_state_is_terminal_input() -> None:
    async with core(sh()) as (api, _):
        _, v = await new_terminal(api)
        for keys in ("a", "M-a", "C-x", "<up>", "TAB", "RET", "<f5>", "SPC"):
            got = api.keys.resolve(parse_keys(keys), v)
            assert isinstance(got, Bound) and got.command == terminal__input.name, keys
            assert got.via == "default", keys


def test_terminal_offers_root_keys_only_at_terminal_buffers() -> None:
    assert all(TERMINAL in o.scope.members for o in terminal_plugin().keys if o.group is None)


# --- terminal-new -------------------------------------------------------------------------------


@async_test
async def test_terminal_new_names_buffers_terminal_then_terminal_2() -> None:
    async with core(sh()) as (api, _):
        first, _ = await new_terminal(api)
        second, _ = await new_terminal(api)
        assert (first, second) == ("*terminal*", "*terminal<2>*")


@async_test
async def test_terminal_new_shows_a_terminal_embed_in_terminal_state() -> None:
    async with core(sh()) as (api, _):
        name, v = await new_terminal(api)
        assert v.buffer.type == TERMINAL and v.buffer.owner == "core"
        assert LIVE_INPUT in v.types
        assert v.embed is not None and isinstance(v.embed.content, Terminal)


@async_test
async def test_terminal_new_opens_in_the_current_main_view() -> None:
    async with core(sh()) as (api, _):
        layout = client(api).layout
        before = client(api).view
        count = len(layout.views())
        name, v = await new_terminal(api)
        assert v is before and v.buffer.name == name
        assert layout.region_of(v) is Region.MAIN and len(layout.views()) == count


@async_test
async def test_init_py_can_open_terminals_in_a_dock_instead() -> None:
    async with core(sh(then=lambda api: api.in_scope(TERMINAL).values.set(REGION, Region.BOTTOM))) as (api, _):
        _, v = await new_terminal(api)
        assert client(api).layout.region_of(v) is Region.BOTTOM


# --- terminal-default ---------------------------------------------------------------------------


async def settle(d: Driver) -> None:
    """Wait for a Frame, by which Event callbacks have run."""
    await d.press("C-g")


async def default_terminal(api: PluginApi) -> View:
    """Run ``terminal-default``; the active View, which shows it."""
    name = await api.commands.run(terminal_default)
    v = client(api).view
    assert v.buffer.name == name and v.buffer.type == TERMINAL
    return v


def placed(api: PluginApi, buffer: Buffer) -> list[Region | None]:
    """The Regions of the Views showing ``buffer``."""
    layout = client(api).layout
    return [layout.region_of(v) for v in layout.views() if v.buffer is buffer]


async def file(api: PluginApi, tmp_path: Path, name: str = "t-file.txt") -> Buffer:
    path = tmp_path / name
    path.write_text("t-text\n", encoding="utf-8")
    return await api.buffers.open(Location(LOCAL, PurePosixPath(path)))


@async_test
async def test_the_default_terminal_opens_in_main_over_an_untouched_scratch() -> None:
    async with core(sh()) as (api, _):
        v = await default_terminal(api)
        assert placed(api, v.buffer) == [Region.MAIN]


@pytest.mark.parametrize("what", ["file", "scratch"])
@async_test
async def test_the_default_terminal_opens_in_the_bottom_dock_while_main_shows_text(tmp_path: Path, what: str) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        main = client(api).view
        if what == "file":
            main.show(await file(api, tmp_path))
        else:
            await d.press("i")
            await d.type("t-notes")
        shown = main.buffer
        v = await default_terminal(api)
        assert placed(api, v.buffer) == [Region.BOTTOM] and main.buffer is shown


@pytest.mark.parametrize("how", ["replace", "split", "tab"])
@async_test
async def test_a_file_shown_in_main_moves_the_default_terminal_to_the_dock(tmp_path: Path, how: str) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        layout = client(api).layout
        v = await default_terminal(api)
        terminal = v.buffer
        pid = await shell_pid(d, v)
        b = await file(api, tmp_path)
        opened = (layout.show_buffer(b, view=v) if how == "replace"
                  else layout.open(b, beside=v) if how == "split" else layout.open_tab(b, beside=v))
        await until(lambda: placed(api, terminal) == [Region.BOTTOM])
        assert layout.active is opened and placed(api, b) == [Region.MAIN]
        docked = await default_terminal(api)
        assert docked.buffer is terminal and placed(api, terminal) == [Region.BOTTOM]
        assert alive(pid) and await shell_pid(d, docked) == pid


@async_test
async def test_a_file_split_without_focus_leaves_focus_in_the_default_terminal(tmp_path: Path) -> None:
    async with core(sh()) as (api, _):
        layout = client(api).layout
        v = await default_terminal(api)
        layout.open(await file(api, tmp_path), beside=v, focus=False)
        await until(lambda: layout.region_of(v) is Region.BOTTOM)
        assert layout.active is v


@async_test
async def test_closing_the_last_file_leaves_the_terminal_docked_until_the_next_command(tmp_path: Path) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        layout = client(api).layout
        main = client(api).view
        b = await file(api, tmp_path)
        main.show(b)
        v = await default_terminal(api)
        terminal = v.buffer
        api.buffers.close(b)
        await settle(d)
        assert placed(api, terminal) == [Region.BOTTOM] and main.buffer.type == TEXT
        layout.focus(main)
        assert await default_terminal(api) is main
        assert placed(api, terminal) == [Region.MAIN] and not layout.docks()


@async_test
async def test_the_default_terminal_stays_in_a_dock_the_user_moved_it_to(tmp_path: Path) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        layout = client(api).layout
        layout.show_buffer(await file(api, tmp_path))
        v = await default_terminal(api)
        layout.move_to_region(v, Region.LEFT)
        layout.show_buffer(await file(api, tmp_path, "t-other.txt"))
        await settle(d)
        assert await default_terminal(api) is v and layout.region_of(v) is Region.LEFT
        for b in [b for b in api.buffers.all() if b.location is not None]:
            api.buffers.close(b)
        layout.focus(layout.recent_view())
        assert await default_terminal(api) is v and layout.region_of(v) is Region.LEFT


@async_test
async def test_floats_reports_and_other_terminals_dont_dock_the_default_terminal(tmp_path: Path) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        layout = client(api).layout
        v = await default_terminal(api)
        layout.float(await file(api, tmp_path), anchor=AtCenter(), width=20, height=4, focus=False)
        layout.open(api.buffers.create("t-report", text="t-text", read_only=True), beside=v, focus=False)
        await settle(d)
        assert layout.region_of(v) is Region.MAIN
        await new_terminal(api)
        await settle(d)
        assert not layout.docks()


@async_test
async def test_an_ended_default_terminal_restarts_and_a_closed_one_starts_afresh() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        v = await default_terminal(api)
        first = v.buffer
        await shows(d, v, r"\S")
        await command(d, KILL_SHELL)
        await until(lambda: NORMAL in v.types)
        assert (await default_terminal(api)).buffer is first
        await until(lambda: LIVE_INPUT in v.types)
        api.buffers.close(first)
        assert (await default_terminal(api)).buffer is not first


@async_test
async def test_terminal_default_in_the_default_terminal_opens_another_beside_it() -> None:
    async with core(sh()) as (api, _):
        layout = client(api).layout
        v = await default_terminal(api)
        default = v.buffer
        name = await api.commands.run(terminal_default)
        assert isinstance(name, str) and name != default.name
        new = layout.active
        assert new is not v and new.buffer.name == name and new.buffer.type == TERMINAL
        assert new.buffer.directory == default.directory and not new.buffer.name.startswith("default-terminal")
        assert layout.region_of(new) is Region.MAIN and v.buffer is default and placed(api, default) == [Region.MAIN]
        assert [x for x in layout.views() if layout.region_of(x) is Region.MAIN and x.buffer.type == TERMINAL] == [v, new]


@async_test
async def test_terminal_default_in_a_docked_default_terminal_opens_another_in_main(tmp_path: Path) -> None:
    async with core(sh()) as (api, _):
        layout = client(api).layout
        shown = await file(api, tmp_path)
        main = layout.show_buffer(shown)
        v = await default_terminal(api)
        default = v.buffer
        assert placed(api, default) == [Region.BOTTOM]
        await api.commands.run(terminal_default)
        new = layout.active
        assert new is main and new.buffer is not default and new.buffer.type == TERMINAL  # in the file's place
        assert new.buffer.directory == default.directory and placed(api, shown) == []
        assert placed(api, default) == [Region.BOTTOM]


@async_test
async def test_terminal_default_in_an_ordinary_terminal_goes_to_the_default_one() -> None:
    async with core(sh()) as (api, _):
        v = await default_terminal(api)
        default = v.buffer
        await new_terminal(api)
        assert (await default_terminal(api)).buffer is default
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 2


@async_test
async def test_terminal_default_without_a_client_never_opens_another() -> None:
    async with core(sh(), attach=False) as (api, d):
        assert d is None
        names = [await api.commands.run(terminal_default) for _ in range(3)]
        assert len(set(names)) == 1 and names[0].startswith("default-terminal")
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 1


@async_test
async def test_two_runs_in_the_default_terminal_open_one_other() -> None:
    async with core(sh()) as (api, _):
        await default_terminal(api)
        names = await asyncio.gather(*(api.commands.run(terminal_default) for _ in range(2)))
        assert len(set(names)) == 1 and not names[0].startswith("default-terminal")
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 2


@async_test
async def test_m_x_terminal_default_from_the_default_terminal_opens_another() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        v = await default_terminal(api)
        await d.press("M-x")
        await until(lambda: client(api).prompt.active is not None)
        await d.type("terminal-default")
        await d.press("RET")
        await until(lambda: client(api).layout.active is not v and client(api).layout.active.buffer.type == TERMINAL)
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 2


class DefaultTool(AgentTool):
    """Runs ``terminal-default`` as the Agent Session; keeps the names."""

    name: ClassVar[str] = "agent-t-default"
    description: ClassVar[str] = "Run terminal-default."
    targets: ClassVar[bool] = False
    input_schema: ClassVar[JsonObject] = {"type": "object", "properties": {}, "additionalProperties": False}
    got: ClassVar[list[Any]] = []

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        DefaultTool.got.append(await ctx.api.commands.run(terminal_default))
        return ToolResult.json(None)


@async_test
async def test_an_agent_running_terminal_default_with_a_client_never_opens_another() -> None:
    DefaultTool.got = []

    def tool(api: UserApi) -> None:
        api.register_extension(DefaultTool)
        allow_agents(api, Tool(DefaultTool.name))

    async with core(sh(agents=True, then=tool)) as (api, d):
        channel = await attached(api, d)
        for _ in range(3):
            result = await channel.call(DefaultTool.name, {})
            assert not result.is_error, result
        assert len(set(DefaultTool.got)) == 1 and DefaultTool.got[0].startswith("default-terminal")
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 1


def at(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def project(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    (root / ".git").mkdir(parents=True)
    (root / "f.txt").write_text("x\n", encoding="utf-8")
    return root


async def visit(api: PluginApi, root: Path) -> View:
    """Show ``root``'s file in the main area."""
    return client(api).layout.show_buffer(await api.buffers.open(at(root / "f.txt")))


async def goes(d: Driver, v: View, to: Path) -> None:
    """The shell in ``v`` goes to ``to`` and reports it."""
    await command(d, f"cd {to} && printf '\\033]7;file://%s\\007' {to}")
    await until(lambda: v.buffer.directory == at(to))


@async_test
async def test_each_workspace_has_its_own_default_terminal_in_one_place(tmp_path: Path) -> None:
    a, b = project(tmp_path, "one"), project(tmp_path, "two")
    async with core(sh()) as (api, _):
        await visit(api, a)
        v = await default_terminal(api)
        first = v.buffer
        assert (first.name, first.directory) == (f"default-terminal: {a}", at(a))
        await visit(api, b)
        assert await default_terminal(api) is v  # in the first one's place
        second = v.buffer
        assert (second.name, second.directory) == (f"default-terminal: {b}", at(b))
        assert placed(api, first) == [] and api.buffers.get(first.id) is first
        await visit(api, a)
        assert v.buffer is second  # showing a file switches nothing
        assert (await default_terminal(api)).buffer is first and placed(api, second) == []


@async_test
async def test_terminal_default_in_one_opens_another_at_its_root_wherever_its_shell_went(tmp_path: Path) -> None:
    a, b = project(tmp_path, "one"), project(tmp_path, "two")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        await visit(api, a)
        v = await default_terminal(api)
        first = v.buffer
        await goes(d, v, b)
        other = (await default_terminal(api)).buffer
        assert other is not first and other.type == TERMINAL and other.directory == at(a)
        assert not other.name.startswith("default-terminal")
        await visit(api, a)
        assert (await default_terminal(api)).buffer is first
        await visit(api, b)
        assert (await default_terminal(api)).buffer is not first


@async_test
async def test_under_current_the_current_workspaces_default_terminal_opens_another_wherever_its_shell_went(
    tmp_path: Path,
) -> None:
    a, b = project(tmp_path, "one"), project(tmp_path, "two")

    def current(api: UserApi) -> None:
        api.values.set(START, StartIn.CURRENT)

    async with core(sh(then=current), hello=dataclasses.replace(WIDE, cwd=str(a))) as (api, d):
        assert d is not None
        v = await default_terminal(api)
        first = v.buffer
        assert first.name == f"default-terminal: {a}"
        await goes(d, v, b)
        other = (await default_terminal(api)).buffer
        assert other is not first and other.directory == at(a)


@async_test
async def test_an_ended_default_terminal_restarts_at_its_root(tmp_path: Path) -> None:
    a, b = project(tmp_path, "one"), project(tmp_path, "two")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        await visit(api, a)
        v = await default_terminal(api)
        await goes(d, v, b)
        await command(d, KILL_SHELL)
        await until(lambda: NORMAL in v.types)
        await default_terminal(api)
        assert v.buffer.directory == at(a)
        await until(lambda: LIVE_INPUT in v.types)
        await goes(d, v, b)
        await command(d, KILL_SHELL)
        await until(lambda: NORMAL in v.types)
        await api.commands.run(terminal_restart)  # this one goes back to where the shell was
        assert v.buffer.directory == at(b)


@async_test
async def test_a_buffer_in_no_workspace_uses_the_current_ones_default_terminal(tmp_path: Path) -> None:
    a = project(tmp_path, "one")
    async with core(sh()) as (api, _):
        await visit(api, a)
        client(api).view.show(api.buffers.create("t-loose"))
        assert (await default_terminal(api)).buffer.name == f"default-terminal: {a}"


@async_test
async def test_cancelling_its_start_leaves_one_default_terminal(tmp_path: Path) -> None:
    a = project(tmp_path, "one")
    async with core(sh()) as (api, _):
        await visit(api, a)
        run = asyncio.ensure_future(api.commands.run(terminal_default))
        await until(lambda: any(b.type == TERMINAL for b in api.buffers.all()))
        run.cancel()
        await asyncio.wait([run])
        await default_terminal(api)
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 1


@async_test
async def test_concurrent_runs_start_one_default_terminal() -> None:
    async with core(sh()) as (api, _):
        names = await asyncio.gather(*(api.commands.run(terminal_default) for _ in range(3)))
        assert len(set(names)) == 1
        assert len([b for b in api.buffers.all() if b.type == TERMINAL]) == 1


@async_test
async def test_each_client_places_the_default_terminal_by_its_own_main_area(tmp_path: Path) -> None:
    async with core(sh()) as (api, _):
        v = await default_terminal(api)
        second = Driver(await api.core.attach(HELLO))
        try:
            one, two = (c.layout for c in api.clients())
            two.show_buffer(await file(api, tmp_path))
            await settle(second)
            assert one.region_of(v) is Region.MAIN
            assert [two.region_of(x) for x in two.views() if x.buffer is v.buffer] == [Region.BOTTOM]
        finally:
            await second.close()


@async_test
async def test_shell_output_appears_in_the_view() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "echo t-$((1+1))-ok")
        await shows(d, v, "t-2-ok")


@async_test
async def test_terminal_new_starts_in_cwd(tmp_path: Path) -> None:
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(tmp_path))
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{tmp_path}") + "$")


@async_test
async def test_terminal_new_expands_tilde_in_cwd() -> None:
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd="~")
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{Path.home()}") + "$")


@async_test
async def test_terminal_new_defaults_to_the_workspace_root(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    (root / "sub").mkdir()
    (root / "sub" / "f.txt").write_text("x", encoding="utf-8")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        b = await api.buffers.open(Location.parse((root / "sub" / "f.txt").as_uri()))
        client(api).view.show(b)
        _, v = await new_terminal(api)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{root}") + "$")


@async_test
async def test_terminal_new_defaults_to_home_without_a_current_workspace(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "f.txt").write_text("x", encoding="utf-8")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        b = await api.buffers.open(Location.parse((plain / "f.txt").as_uri()))
        client(api).view.show(b)
        _, v = await new_terminal(api)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{Path.home()}") + "$")


@async_test
async def test_terminal_new_defaults_to_the_buffers_workspace_not_the_current_one(tmp_path: Path) -> None:
    root, other = project(tmp_path, "one"), project(tmp_path, "two")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        await visit(api, root)
        await visit(api, other)
        assert client(api).workspace == Workspace(at(root))
        _, v = await new_terminal(api)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{other}") + "$")


@async_test
async def test_terminal_new_in_a_terminal_starts_in_the_workspace_its_shell_went_to(tmp_path: Path) -> None:
    """One kelpye never looked at before."""
    root, other = project(tmp_path, "one"), project(tmp_path, "two")
    (other / "sub").mkdir()
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        await visit(api, root)
        _, v = await new_terminal(api)
        await goes(d, v, other / "sub")
        _, second = await new_terminal(api)
        assert second.buffer.directory == at(other)


@async_test
async def test_a_terminal_starts_on_a_remote_host() -> None:
    fake = _Remote({"/home/u": None}, ptys={"/bin/sh": FakePty})

    def setup(api: UserApi) -> None:
        class Factory:
            async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
                return fake

        sh()(api)
        api.provide_hosts("t-fake", Factory())
        api.values.set(HOSTS, {"t-remote": {"type": "t-fake"}})

    async with core(setup) as (api, _):
        _, v = await new_terminal(api, host="t-remote")
        assert v.buffer.directory == Location.parse("t-remote:/home/u")
        assert [cwd for _, _, cwd, _ in fake.spawned_ptys] == [PurePosixPath("/home/u")]


@async_test
async def test_the_shell_gets_term_colorterm_kelpye_terminal_then_terminal_env() -> None:
    env = {"T_VAR": "t-val", "COLORTERM": "t-mine"}  # terminal.env comes last, so it wins
    async with core(sh(env=env)) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-env:$TERM:$COLORTERM:$KELPYE_TERMINAL:$T_VAR"')
        await shows(d, v, f"t-env:xterm-256color:t-mine:{v.buffer.id}:t-val")


@async_test
async def test_editor_and_visual_come_from_terminal_editor_when_its_program_is_on_path() -> None:
    async with core(sh(editor="sh -c true")) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-ed:$EDITOR:$VISUAL"')
        await shows(d, v, "t-ed:sh -c true:sh -c true")


@async_test
async def test_terminal_editor_is_skipped_when_its_program_is_missing_and_terminal_env_overrides_it() -> None:
    inherited = os.environ.get("EDITOR", "")
    async with core(sh(editor="t-no-such-program --wait")) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-ed:$EDITOR."')
        await shows(d, v, re.escape(f"t-ed:{inherited}."))
    async with core(sh(editor="sh", env={"EDITOR": "t-mine"})) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-ed:$EDITOR:$VISUAL"')
        await shows(d, v, "t-ed:t-mine:sh")


@async_test
async def test_colorterm_is_truecolor_by_default() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-env:$COLORTERM"')
        await shows(d, v, "t-env:truecolor")


@async_test
async def test_terminal_shell_is_the_program_run(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)


@async_test
async def test_the_view_title_is_host_cwd_and_who_then_program_title(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, osc7(tmp_path) + osc2("t-prog"))
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: title(api, v) == f"{suffix(str(tmp_path))} — t-prog")


@async_test
async def test_the_view_title_without_a_program_title_is_host_cwd_and_who(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, osc7(tmp_path))
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: title(api, v) == suffix(str(tmp_path)))


@async_test
async def test_the_view_title_shows_home_as_tilde(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, osc7(Path.home() / "t-sub"))
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: title(api, v).startswith(suffix("~/t-sub")))


@needs_bash
@async_test
async def test_the_view_title_follows_the_directory_the_shell_reports(tmp_path: Path) -> None:
    sub = tmp_path / "t-sub"
    sub.mkdir()
    async with core(with_terminal(shell=(BASH,))) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(tmp_path))
        await until(lambda: title(api, v).startswith(suffix(str(tmp_path))))
        await command(d, f"cd {sub}")
        await until(lambda: title(api, v).startswith(suffix(str(sub))))


@pytest.mark.security
@async_test
async def test_a_program_title_cant_replace_kelpyes_part_of_the_title(tmp_path: Path) -> None:
    forged = "t-x — evil:/ · you"
    setup, _ = probe(tmp_path, osc7(tmp_path) + osc2(forged))
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: "t-x" in title(api, v))
        got = title(api, v)
        assert got.startswith(f"{suffix(str(tmp_path))} — "), got  # first, so a long title can't hide it
        assert got.endswith(forged), got


# --- keys in TERMINAL ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("keys", "sent"),
    [("C-x", b"\x18"), ("M-a", b"\x1ba"), ("C-\\ M-x", b"\x1bx"), ("<up>", b"\x1b[A"), ("TAB", b"\t"),
     ("a", b"a"), ("RET", b"\r")],
)
@async_test
async def test_keys_in_terminal_state_reach_the_program(tmp_path: Path, keys: str, sent: bytes) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press(keys)
        await logged_input(log, sent)


@async_test
async def test_m_x_opens_the_command_picker_in_terminal_state(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press("M-x")
        await until(lambda: client(api).prompt.active is not None)
        assert b"\x1bx" not in log.read_bytes()
        assert LIVE_INPUT in v.types


@async_test
async def test_c_g_stays_kelpyes_quit_and_doesnt_reach_the_program(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press("C-g")
        await d.press("a")
        await logged_input(log, b"a")
        assert log.read_bytes() == b"a"
        assert LIVE_INPUT in v.types


@pytest.mark.parametrize(("keys", "sent"), [("C-\\ C-\\", b"\x1c"), ("C-\\ g", b"\x07"), ("C-\\ M-SPC", b"\x1b "),
                                           ("C-\\ C-q C-h", b"\x08"), ("C-h", b"\x08"),
                                           ("C-\\ C-v", b"\x16"), ("C-c", b"\x03")])
@async_test
async def test_c_backslash_prefix_sends_a_literal_key(tmp_path: Path, keys: str, sent: bytes) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press(keys)
        await d.press("a")
        await logged_input(log, b"a")
        assert log.read_bytes() == sent + b"a"


# --- copy mode ----------------------------------------------------------------------------------


@async_test
async def test_copy_mode_is_normal_state_over_screen_and_scrollback_read_only() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "seq 1 60; echo t-$((1+2))-done")
        await shows(d, v, "t-3-done")
        await d.press("C-\\ C-n")
        assert NORMAL in v.types
        text = [line.rstrip() for line in str(v.buffer.text).splitlines()]
        assert "1" in text and "60" in text and "t-3-done" in text  # scrolled off and on screen
        assert v.buffer.read_only


@async_test
async def test_yanking_in_copy_mode_works_as_anywhere() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "echo t-yank-$((40+2))")
        await shows(d, v, "t-yank-42")
        await d.press("C-\\ C-n")
        row = [line.rstrip() for line in str(v.buffer.text).splitlines()].index("t-yank-42")
        v.select(SelectionSet((Selection(Position(row, 0), Position(row, 0)),)))
        await d.press("y y")
        await until(lambda: d.clipboard is not None and "t-yank-42" in d.clipboard)
        assert d.clipboard is not None and "echo" not in d.clipboard


@pytest.mark.parametrize("keys", ["v", "V", "d", "x", "u"])
@async_test
async def test_editing_keys_in_copy_mode_change_nothing(keys: str) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "echo t-$((1+1))-ok")
        await shows(d, v, "t-2-ok")
        await d.press("C-\\ C-n")
        before = str(v.buffer.text)
        await d.press(keys)
        assert NORMAL in v.types and VISUAL not in v.types
        assert str(v.buffer.text) == before


@pytest.mark.parametrize("keys", ["i", "a", "q"])
@async_test
async def test_leaving_copy_mode_returns_to_terminal_state(keys: str) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await d.press("C-\\ C-n")
        assert NORMAL in v.types
        await d.press(keys)
        assert LIVE_INPUT in v.types
        await command(d, "echo t-$((2+5))-back")
        await shows(d, v, "t-7-back")


@async_test
async def test_copy_mode_again_after_the_scrollback_was_cleared() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "seq 1 200; echo t-$((1+2))-done")
        await shows(d, v, "t-3-done")
        await d.press("C-\\ C-n")
        before = v.buffer.text.line_count
        assert v.top_line > 0
        await d.press("i")
        await command(d, "printf '\\033[3J\\033[H\\033[2J'; echo t-$((2+2))-clear")
        await shows(d, v, "t-4-clear")
        await d.press("C-\\ C-n")
        assert NORMAL in v.types and v.buffer.text.line_count < before
        assert any("t-4-clear" in line for line in d.lines(v.id))


@async_test
async def test_other_views_keep_updating_during_copy_mode() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        layout = client(api).layout
        other = layout.split(v, focus=False)
        assert LIVE_INPUT in other.types
        await command(d, "sleep 0.5; echo t-late-$((1+1))")
        await d.press("C-\\ C-n")
        assert NORMAL in v.types
        await shows(d, other, "t-late-2")
        assert "t-late-2" not in str(v.buffer.text)  # the text is as of when copy mode started


# --- lifetime -----------------------------------------------------------------------------------


@async_test
async def test_closing_a_view_leaves_the_shell_running() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        layout = client(api).layout
        other = layout.split(v, focus=False)
        other.show(next(b for b in api.buffers.all() if b.name != name))
        layout.close(v)
        await asyncio.sleep(0.3)
        assert alive(pid)
        b = buffer_named(api, name)
        assert b is not None
        other.show(b)
        layout.focus(other)
        assert LIVE_INPUT in other.types
        await command(d, "echo t-$((2+2))-again")
        await shows(d, other, "t-4-again")


@pytest.mark.parametrize("status", [0, 3])
@pytest.mark.parametrize("browsing", [False, True])
@async_test
async def test_a_shell_that_exits_closes_its_buffer(status: int, browsing: bool) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        b = v.buffer
        await shows(d, v, r"\S")  # the prompt
        if browsing:
            await d.type(f"sleep 0.3; exit {status}")
            await d.press("RET")
            await api.commands.run("console-browse", view=v)
            assert NORMAL in v.types
        else:
            await command(d, f"exit {status}")
        await until(lambda: b not in api.buffers.all())
        assert v in client(api).layout.views() and v.buffer is not b  # the main area's View shows another


@async_test
async def test_a_default_terminal_whose_shell_exits_closes_and_starts_afresh() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        v = await default_terminal(api)
        first = v.buffer
        await shows(d, v, r"\S")
        await command(d, "exit")
        await until(lambda: first not in api.buffers.all())
        again = (await default_terminal(api)).buffer
        assert again is not first and again.name == first.name


@async_test
async def test_a_killed_shell_stays_with_a_final_line_in_copy_mode() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await shows(d, v, r"\S")
        await command(d, KILL_SHELL)
        await until(lambda: NORMAL in v.types)
        assert "killed by signal 9" in str(v.buffer.text)


@async_test
async def test_a_shell_that_fails_before_any_input_stays() -> None:
    async with core(with_terminal(shell=("/bin/sh", "-c", "echo t-broken; exit 2"))) as (api, _):
        _, v = await new_terminal(api)
        await until(lambda: NORMAL in v.types)
        assert "t-broken" in str(v.buffer.text) and v.buffer in api.buffers.all()


@needs_bash
@async_test
async def test_r_restarts_the_shell_in_the_last_reported_directory(tmp_path: Path) -> None:
    sub = tmp_path / "t-sub"
    sub.mkdir()
    async with core(with_terminal(shell=(BASH,)), hello=WIDE) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(tmp_path))
        await command(d, f"cd {sub}")
        await command(d, KILL_SHELL)
        await until(lambda: NORMAL in v.types)
        await d.press("r")
        await until(lambda: LIVE_INPUT in v.types)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{sub}") + "$")


@async_test
async def test_terminal_restart_is_refused_while_the_shell_runs() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        with pytest.raises(Exception):
            await api.commands.run(terminal_restart, view=v)
        assert alive(pid)


@async_test
async def test_a_running_job_is_a_close_reason_and_an_idle_shell_has_none() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await shell_pid(d, v)
        assert list(await api.buffers.close_reasons(v.buffer)) == []
        await command(d, "sleep 30")
        await asyncio.sleep(0.3)
        assert "sleep is running" in await api.buffers.close_reasons(v.buffer)


@async_test
async def test_killing_the_buffer_during_a_job_asks_naming_it_and_no_keeps_it() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        await command(d, "sleep 30")
        await asyncio.sleep(0.3)
        task = asyncio.create_task(api.commands.run("buffer-kill", view=v))
        await prompted(api)
        assert "sleep is running" in prompt_text(api)
        answer(api, "no")
        await finish(task)
        assert buffer_named(api, name) is not None and alive(pid)


@async_test
async def test_killing_the_buffer_during_a_job_and_answering_yes_kills_the_shell() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        await command(d, "sleep 30")
        await asyncio.sleep(0.3)
        task = asyncio.create_task(api.commands.run("buffer-kill", view=v))
        await prompted(api)
        assert "sleep is running" in prompt_text(api)
        answer(api, "yes")
        await finish(task)
        assert buffer_named(api, name) is None
        await until(lambda: not alive(pid))


@async_test
async def test_killing_the_buffer_of_an_idle_shell_doesnt_ask() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        await asyncio.wait_for(api.commands.run("buffer-kill", view=v), WAIT)
        assert buffer_named(api, name) is None
        await until(lambda: not alive(pid))


# --- what programs send -------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_osc_52_write_sets_the_clipboard_when_allowed(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, osc52("t-clip"), clipboard_write="allow")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: d.clipboard == "t-clip")


@pytest.mark.security
@async_test
async def test_an_osc_52_write_past_max_clipboard_bytes_doesnt_reach_the_clipboard(tmp_path: Path) -> None:
    big = "B" * (MAX_CLIPBOARD_BYTES + 1024)
    setup, _ = probe(tmp_path, osc52(big) + osc52("t-small"), clipboard_write="allow")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: d.clipboard == "t-small")
        sent = [o.text for o in d.outputs if isinstance(o, Clipboard)]
        assert all(len(t.encode()) <= MAX_CLIPBOARD_BYTES for t in sent)
        assert all("BBBB" not in t for t in sent)


@pytest.mark.security
@async_test
async def test_osc_52_read_sends_at_most_max_clipboard_bytes(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07\x1b[c", clipboard_read="allow")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "S" * (MAX_CLIPBOARD_BYTES + 1024)
        _, v = await new_terminal(api)
        await ready(d, v)
        await logged_input(log, b"\x1b[?")  # the device attributes reply, sent after the read
        await asyncio.sleep(0.2)
        for m in re.finditer(rb"\x1b\]52;[^;]*;([A-Za-z0-9+/=]*)", log.read_bytes()):
            assert len(base64.b64decode(m.group(1))) <= MAX_CLIPBOARD_BYTES


@pytest.mark.security
@async_test
async def test_a_reported_directory_doesnt_change_clipboard_policy(tmp_path: Path) -> None:
    """Settings are resolved at the directory the shell started in; a
    directory the program reports (OSC 7, untrusted) moves the Buffer's
    ``directory`` but not its policy."""
    start, reported = tmp_path / "t-start", tmp_path / "t-reported"
    start.mkdir()
    reported.mkdir()

    def then(api: UserApi) -> None:
        api.in_scope(directory(LOCAL, str(reported))).values.set(CLIPBOARD_WRITE, "allow")

    setup, _ = probe(tmp_path, osc7(reported) + osc52("t-clip"), clipboard_write="deny", then=then)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(start))
        await ready(d, v)
        await until(lambda: v.buffer.directory == Location(LOCAL, PurePosixPath(reported)))
        await asyncio.sleep(0.3)
        assert d.clipboard is None
        assert client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_osc_52_write_is_ignored_when_denied(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, osc52("t-clip"), clipboard_write="deny")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await asyncio.sleep(0.3)
        assert d.clipboard is None
        assert client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_osc_52_read_asks_naming_the_host_when_prompt(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07", clipboard_read="prompt")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        _, v = await new_terminal(api)
        await ready(d, v)
        await prompted(api)
        assert str(LOCAL) in prompt_text(api)
        client(api).prompt.cancel()
        await asyncio.sleep(0.3)
        got = log.read_bytes()
        assert b"\x1b]52" not in got and base64.b64encode(b"t-secret") not in got


@pytest.mark.security
@async_test
async def test_osc_52_read_is_answered_when_allowed(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07", clipboard_read="allow")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        _, v = await new_terminal(api)
        await ready(d, v)
        await logged_input(log, base64.b64encode(b"t-secret"))


@pytest.mark.security
@async_test
async def test_osc_52_read_is_never_answered_when_denied(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07\x1b[c", clipboard_read="deny")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        _, v = await new_terminal(api)
        await ready(d, v)
        await logged_input(log, b"\x1b[?")  # the device attributes reply, sent after the read
        await asyncio.sleep(0.2)
        assert client(api).prompt.active is None
        assert b"\x1b]52" not in log.read_bytes()


@pytest.mark.security
@async_test
async def test_titles_are_sanitized_and_cut_to_max_title(tmp_path: Path) -> None:
    out = b"\x1b]2;t-ti\x01t\x7fle" + b"A" * (MAX_TITLE * 4) + b"\x07"
    setup, _ = probe(tmp_path, out)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: "t-ti" in title(api, v))
        got = title(api, v)
        assert not any(ord(c) < 0x20 or 0x7F <= ord(c) < 0xA0 for c in got)
        assert max(len(run) for run in re.findall("A+", got)) <= MAX_TITLE
        ours, sep, program = got.partition(" — ")
        assert sep and len(program) <= MAX_TITLE and ours.endswith(" · you"), got


@pytest.mark.security
@async_test
async def test_harmless_queries_are_answered_but_title_reports_arent(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]2;t-secret-title\x07\x1b[21t\x1b[c\x1b[6n")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await until(lambda: re.search(rb"\x1b\[\d+;\d+R", log.read_bytes()) is not None)  # CPR, sent last
        got = log.read_bytes()
        assert b"\x1b[?" in got  # device attributes
        assert b"\x1b]" not in got and b"t-secret-title" not in got  # no title report


@pytest.mark.security
@async_test
async def test_hyperlinks_open_only_by_terminal_open_link_after_showing_the_target(tmp_path: Path) -> None:
    target = "https://example.com/t-target"
    setup, _ = probe(tmp_path, f"\x1b]8;;{target}\x07t-link\x1b]8;;\x07\r\n".encode())
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await shows(d, v, "t-link")
        assert client(api).prompt.active is None  # output alone opens nothing
        await d.press("C-\\ C-n")
        rows = str(v.buffer.text).splitlines()
        row = next(i for i, line in enumerate(rows) if "t-link" in line)
        col = rows[row].index("t-link")
        v.select(SelectionSet((Selection(Position(row, col), Position(row, col)),)))
        task = asyncio.create_task(api.commands.run(terminal_link_open, view=v))
        await prompted(api)
        assert target in prompt_text(api)
        client(api).prompt.cancel()
        await finish(task)


# --- copy ---------------------------------------------------------------------------------------


async def mouse_on(d: Driver, v: View, kind: MouseKind, text: str, offset: int = 0, clicks: int = 1) -> None:
    """Mouse 1 at the cell ``offset`` columns from where the View draws ``text``."""
    vf = d.view_frame(v.id)
    assert vf is not None
    row, col = cell_of(d, v, text)
    await d.send(Mouse(kind, vf.area.top + row, vf.area.left + vf.gutter_width + col + offset, button=1, clicks=clicks))


def selected(v: View) -> str:
    return v.buffer.text.slice(v.selections.main.range)


@pytest.mark.parametrize("before", [b"", b"t-old\r\n" * 100, b"t-old\r\n" * 100 + b"\x1b[2J\x1b[H"],
                         ids=["screen", "scrollback", "cleared"])
@async_test
async def test_dragging_selects_and_c_c_copies_then_interrupts_again(tmp_path: Path, before: bytes) -> None:
    setup, log = probe(tmp_path, before + b"see t-word here\r\n")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await mouse_on(d, v, MouseKind.PRESS, "t-word")
        assert LIVE_INPUT in v.types
        await mouse_on(d, v, MouseKind.DRAG, "t-word", 3)
        assert NORMAL in v.types and selected(v) == "t-w"
        await mouse_on(d, v, MouseKind.DRAG, "t-word", 6)  # the text hasn't moved under the pointer
        await mouse_on(d, v, MouseKind.RELEASE, "t-word", 6)
        assert selected(v) == "t-word"
        await d.press("C-c")
        await until(lambda: d.clipboard == "t-word")
        assert LIVE_INPUT in v.types and log.read_bytes() == b""
        await d.press("C-c")
        await logged_input(log, b"\x03")


@async_test
async def test_dragging_after_wide_characters_selects_what_is_under_the_pointer(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, "漢字 t-word\r\n".encode())
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        vf = d.view_frame(v.id)
        assert vf is not None
        row, _ = cell_of(d, v, "t-word")
        top, left = vf.area.top + row, vf.area.left + vf.gutter_width
        await d.send(Mouse(MouseKind.PRESS, top, left + 5, button=1))  # two wide characters and a space
        await d.send(Mouse(MouseKind.DRAG, top, left + 11, button=1))
        assert selected(v) == "t-word"


@pytest.mark.parametrize(("clicks", "want"), [(2, "t-word"), (3, "see t-word here")])
@async_test
async def test_double_and_triple_clicks_select_a_word_and_a_line(tmp_path: Path, clicks: int, want: str) -> None:
    setup, _ = probe(tmp_path, b"see t-word here\r\n")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        for n in range(1, clicks + 1):
            await mouse_on(d, v, MouseKind.PRESS, "t-word", 1, n)
            await mouse_on(d, v, MouseKind.RELEASE, "t-word", 1, n)
        assert NORMAL in v.types and selected(v).rstrip() == want


@async_test
async def test_a_plain_click_stays_in_the_terminal(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await mouse_on(d, v, MouseKind.PRESS, "t-ready")
        await mouse_on(d, v, MouseKind.RELEASE, "t-ready")
        await mouse_on(d, v, MouseKind.DRAG, "t-ready", 3)  # the press was released
        assert LIVE_INPUT in v.types


@pytest.mark.parametrize("mode", [b"1000", b"1002"], ids=["clicks-only", "drags"])
@async_test
async def test_dragging_in_a_program_that_asked_for_the_mouse_selects_nothing(tmp_path: Path, mode: bytes) -> None:
    setup, log = probe(tmp_path, b"\x1b[?" + mode + b"h\x1b[?1006h")
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await mouse_on(d, v, MouseKind.PRESS, "t-ready")
        await mouse_on(d, v, MouseKind.DRAG, "t-ready", 3)
        await mouse_on(d, v, MouseKind.RELEASE, "t-ready", 3)
        await logged_input(log, b"m")
        assert LIVE_INPUT in v.types


@async_test
async def test_c_c_in_copy_mode_with_nothing_selected_only_goes_back(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-kept"
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press("C-\\ C-n")
        await d.press("C-c")
        assert LIVE_INPUT in v.types
        await d.press("a")
        await logged_input(log, b"a")
        assert log.read_bytes() == b"a" and d.clipboard == "t-kept"


@async_test
async def test_c_c_after_the_shell_ended_copies_and_stays() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, f"echo t-last; {KILL_SHELL}")
        await until(lambda: NORMAL in v.types)
        row = [line.rstrip() for line in str(v.buffer.text).splitlines()].index("t-last")
        v.select(SelectionSet((Selection(Position(row, 0), Position(row, 6)),)))
        await d.press("C-c")
        await until(lambda: d.clipboard == "t-last")
        assert NORMAL in v.types and selected(v) == ""


# --- paste --------------------------------------------------------------------------------------


@pytest.mark.parametrize("copy_mode", [False, True])
@async_test
async def test_c_v_pastes(tmp_path: Path, copy_mode: bool) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one"
        _, v = await new_terminal(api)
        await ready(d, v)
        if copy_mode:
            await d.press("C-\\ C-n")
        await d.press("C-v")
        await logged_input(log, b"t-one")
        assert log.read_bytes() == b"t-one"


@async_test
async def test_paste_is_bracketed_when_the_program_asked(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b[?2004h")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one\nt-two"
        _, v = await new_terminal(api)
        await ready(d, v)
        await asyncio.wait_for(api.commands.run(terminal_paste, view=v), WAIT)  # no question
        await logged_input(log, b"\x1b[201~")
        assert log.read_bytes() == b"\x1b[200~t-one\rt-two\x1b[201~"


@pytest.mark.security
@async_test
async def test_a_multi_line_paste_without_bracketed_paste_asks_first(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one\nrm -rf t-two"
        _, v = await new_terminal(api)
        await ready(d, v)
        task = asyncio.create_task(api.commands.run(terminal_paste, view=v))
        await prompted(api)
        client(api).prompt.cancel()
        await finish(task)
        await asyncio.sleep(0.2)
        assert log.read_bytes() == b""


@async_test
async def test_a_confirmed_multi_line_paste_sends_newlines_as_carriage_returns(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one\nt-two"
        _, v = await new_terminal(api)
        await ready(d, v)
        task = asyncio.create_task(api.commands.run(terminal_paste, view=v))
        await prompted(api)
        answer(api, "yes")
        await asyncio.wait_for(task, WAIT)
        await logged_input(log, b"t-two")
        assert log.read_bytes() == b"t-one\rt-two"


@async_test
async def test_a_single_line_paste_without_bracketed_paste_is_sent(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one"
        _, v = await new_terminal(api)
        await ready(d, v)
        await asyncio.wait_for(api.commands.run(terminal_paste, view=v), WAIT)
        await logged_input(log, b"t-one")
        assert b"\x1b[200~" not in log.read_bytes()


# --- Settings -----------------------------------------------------------------------------------


def test_every_setting_is_the_users_alone_and_read_at_a_directory_but_open_file_in_at_the_view() -> None:
    for s in SETTINGS:
        assert s.user_only, s.name
        assert s.read_at == ("view" if s is OPEN_FILE_IN else "directory"), s.name
        assert s.name.startswith(f"{PLUGIN}."), s.name


BAD_VALUES: list[tuple[Any, Any]] = [
    (SHELL, "/bin/sh"), (SHELL, ("",)), (SHELL, ("/bin/sh", "a\0b")), (SHELL, (1,)),
    (ENV, {"A=B": "x"}), (ENV, {"": "x"}), (ENV, {"A": "x\0"}), (ENV, {"A": 1}), (ENV, ["A"]),
    (SHELL_INTEGRATION, "yes"),
    (CLIPBOARD_WRITE, "ask"), (CLIPBOARD_READ, True),
    (SCROLLBACK_LINES, -1), (SCROLLBACK_LINES, 1_000_001), (SCROLLBACK_LINES, True), (SCROLLBACK_LINES, 1.0),
    (AGENT_OUTPUT_MAX, 0), (AGENT_OUTPUT_MAX, 1_000_001),
    (OPEN_FILE_IN, "split"), (OPEN_FILE_IN, "Tab"), (OPEN_FILE_IN, 1),
]


@async_test
async def test_bad_setting_values_are_refused() -> None:
    accepted: list[tuple[str, Any]] = []

    def then(api: UserApi) -> None:
        for setting, value in BAD_VALUES:
            try:
                api.values.set(setting, value)
            except ValueError:
                continue
            accepted.append((setting.name, value))

    async with core(with_terminal(then=then)) as (api, _):
        assert accepted == []
        v = client(api).view
        for s in SETTINGS:
            assert api.settings.get(s, v) == s.default, s.name


@pytest.mark.security
@async_test
async def test_settings_are_refused_to_anyone_but_the_users_config() -> None:
    async with core(with_terminal()) as (api, _):
        kid = api.child("t-kid")
        for s in SETTINGS:
            with pytest.raises(PermissionError):
                kid.values.set(s, s.default)


@async_test
async def test_a_hosts_terminal_env_replaces_the_user_wide_one() -> None:
    def then(api: UserApi) -> None:
        api.in_scope(directory(LOCAL)).values.set(ENV, {"T_VAR": "t-host"})

    async with core(sh(env={"T_VAR": "t-user", "T_ONLY": "t-user-only"}, then=then)) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-var:$T_VAR:${T_ONLY:-unset}"')
        await shows(d, v, "t-var:t-host:unset")


# --- Agent Tools ----------------------------------------------------------------------------------


def bash_agents(**config: Any) -> Callable[[UserApi], None]:
    assert BASH is not None
    return with_terminal(agents=True, shell=(BASH,), **config)


RUN_KEYS = {"terminal", "host", "cwd", "command", "status", "exit_code", "output", "cut", "duration_ms", "untrusted"}
SCREEN_KEYS = {"lines", "cursor", "cols", "rows", "alt_screen", "running", "exit_code", "untrusted"}


@pytest.mark.security
@async_test
async def test_the_agent_tools_are_their_own_permissions_and_the_plugin_adds_no_rules() -> None:
    cls = terminal_plugin()
    async with core(lambda api: api.enable(cls)) as (api, _):  # no starter: no agent.permissions keys
        names = {t.name for t in api.extension_types(AgentTool)}
        assert {AGENT_RUN, AGENT_HISTORY, AGENT_SEND_KEYS, AGENT_READ_SCREEN} <= names
        commands = (terminal_new.name, terminal_default.name, terminal__input.name, terminal_copy.name, terminal_paste.name, terminal_restart.name,
                    terminal_link_open.name)
        for name in (AGENT_RUN, AGENT_HISTORY, AGENT_SEND_KEYS, AGENT_READ_SCREEN, *commands):
            assert api.agent_permissions.decide(name).policy == "prompt", name


@needs_bash
@async_test
async def test_run_returns_output_and_exit_code() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "printf 't-%s\\n' out; false"}))
        assert set(got) == RUN_KEYS
        assert (got["status"], got["exit_code"], got["cut"], got["untrusted"]) == ("exited", 1, 0, True)
        assert got["host"] == str(LOCAL) and got["command"] == "printf 't-%s\\n' out; false"
        assert "t-out" in got["output"] and "printf" not in got["output"]
        assert isinstance(got["duration_ms"], int) and got["duration_ms"] >= 0
        b = buffer_named(api, got["terminal"])
        assert b is not None and b.type == TERMINAL


@needs_bash
@async_test
async def test_run_in_cwd(tmp_path: Path) -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "pwd", "cwd": str(tmp_path)}))
        assert got["output"].strip() == str(tmp_path) and got["cwd"] == str(tmp_path)


@needs_bash
@async_test
async def test_run_times_out_leaving_the_command_running_and_refuses_another() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "sleep 5", "timeout": 1}))
        assert (got["status"], got["exit_code"]) == ("timeout", None)
        screen = payload(await channel.call(AGENT_READ_SCREEN, {"terminal": got["terminal"]}))
        assert screen["running"] is True
        again = await channel.call(AGENT_RUN, {"command": "true", "terminal": got["terminal"]})
        assert again.is_error


@pytest.mark.security
@needs_bash
@pytest.mark.parametrize("bad", ["echo a\x03", "echo \x1b[31m", "echo a\rb", "echo \x00"])
@async_test
async def test_run_refuses_control_characters(bad: str) -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        assert (await channel.call(AGENT_RUN, {"command": bad})).is_error


@needs_bash
@async_test
async def test_run_allows_newlines() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "echo t-a\necho t-b"}))
        assert "t-a" in got["output"] and "t-b" in got["output"]


@needs_bash
@async_test
async def test_run_cuts_output_from_the_front_past_agent_output_max() -> None:
    async with core(bash_agents(agent_output_max=100)) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "printf 'T-HEAD%0300dT-TAIL\\n' 0"}))
        assert len(got["output"]) <= 100 and got["output"].rstrip().endswith("T-TAIL")
        assert "T-HEAD" not in got["output"]
        assert got["cut"] + len(got["output"]) in (312, 313)  # with or without the final newline


@needs_bash
@async_test
async def test_the_sessions_own_terminal_is_labelled_and_ends_with_the_session() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_RUN, {"command": "echo t-pid-$$"}))
        pid = int(re.search(r"t-pid-(\d+)", got["output"]).group(1))  # type: ignore[union-attr]
        b = buffer_named(api, got["terminal"])
        assert b is not None
        v = client(api).view
        v.show(b)
        await until(lambda: title(api, v).partition(" — ")[0].endswith(f" · {channel.label}"))
        await channel.close()
        await until(lambda: not alive(pid))
        assert buffer_named(api, got["terminal"]) is not None


@needs_bash
@async_test
async def test_history_returns_command_records_oldest_first() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        first = payload(await channel.call(AGENT_RUN, {"command": "true"}))
        payload(await channel.call(AGENT_RUN, {"command": "false", "terminal": first["terminal"]}))
        got = records(payload(await channel.call(AGENT_HISTORY, {"terminal": first["terminal"]})))
        fields = {f.name for f in dataclasses.fields(CommandRecord)}
        assert all(set(r) == fields for r in got)
        assert [(r["command"], r["exit_code"]) for r in got[-2:]] == [("true", 0), ("false", 1)]
        assert got[-2]["id"] < got[-1]["id"]
        assert all(r["terminal"] == first["terminal"] and r["host"] == str(LOCAL) for r in got)
        for r in got:
            lines = r["output_lines"]
            assert lines is None or (
                isinstance(lines, list) and len(lines) == 2 and all(isinstance(n, int) for n in lines)
                and lines[0] <= lines[1]), r
        one = records(payload(await channel.call(AGENT_HISTORY, {"terminal": first["terminal"], "limit": 1})))
        assert one == got[-1:]
        two = records(payload(await channel.call(AGENT_HISTORY, {"terminal": first["terminal"], "limit": 2})))
        assert two == got[-2:]
        since = records(payload(await channel.call(
            AGENT_HISTORY, {"terminal": first["terminal"], "since": got[-2]["id"]})))
        assert since == got[-1:]


@needs_bash
@async_test
async def test_run_and_history_are_refused_without_shell_integration() -> None:
    async with core(bash_agents(shell_integration=False)) as (api, d):
        channel = await attached(api, d)
        assert (await channel.call(AGENT_RUN, {"command": "true"})).is_error
        assert (await channel.call(AGENT_HISTORY, {})).is_error


@async_test
async def test_send_keys_requires_exactly_one_of_keys_or_text() -> None:
    async with core(with_terminal(agents=True, shell=("/bin/sh",))) as (api, d):
        channel = await attached(api, d)
        assert (await channel.call(AGENT_SEND_KEYS, {})).is_error
        assert (await channel.call(AGENT_SEND_KEYS, {"keys": "a", "text": "a"})).is_error


@async_test
async def test_send_keys_and_read_screen_on_the_sessions_own_terminal() -> None:
    async with core(with_terminal(agents=True, shell=("/bin/sh",))) as (api, d):
        channel = await attached(api, d)
        sent = payload(await channel.call(AGENT_SEND_KEYS, {"text": "echo t-sk-$((3+3))"}))
        assert set(sent) == {"running"} and sent["running"] in (True, False, None)
        payload(await channel.call(AGENT_SEND_KEYS, {"keys": "RET"}))

        async def screen() -> dict[str, Any]:
            return payload(await channel.call(AGENT_READ_SCREEN, {}))  # type: ignore[no-any-return]

        got = await screen()
        for _ in range(100):
            if any("t-sk-6" == line.strip() for line in got["lines"]):
                break
            await asyncio.sleep(0.05)
            got = await screen()
        assert set(got) == SCREEN_KEYS
        assert any("t-sk-6" == line.strip() for line in got["lines"])
        assert isinstance(got["cols"], int) and isinstance(got["rows"], int)
        assert (got["alt_screen"], got["running"], got["exit_code"], got["untrusted"]) == (False, False, None, True)


@async_test
async def test_read_screen_names_the_users_terminal() -> None:
    async with core(with_terminal(agents=True, shell=("/bin/sh",))) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        await command(d, "echo t-$((1+1))-ok")
        await shows(d, v, "t-2-ok")
        channel = await attached(api, d)
        got = payload(await channel.call(AGENT_READ_SCREEN, {"terminal": name, "scrollback": 10}))
        assert any(line.strip() == "t-2-ok" for line in got["lines"])


@pytest.mark.security
@async_test
async def test_agent_keys_into_the_users_terminal_are_checked_as_terminal_input(tmp_path: Path) -> None:
    def then(api: UserApi) -> None:
        allow_agents(api)  # the tools; terminal--input is checked like any Command
        api.values.update(AGENT_PERMISSIONS, {terminal__input: "prompt"})

    setup, log = probe(tmp_path, then=then)
    async with core(setup) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        await ready(d, v)
        channel = await attached(api, d)
        call = asyncio.create_task(channel.call(AGENT_SEND_KEYS, {"terminal": name, "text": "t-agent"}))
        await prompted(api)
        assert terminal__input.name in prompt_text(api)
        await deny(d)
        await asyncio.wait_for(call, WAIT)
        await asyncio.sleep(0.2)
        assert b"t-agent" not in log.read_bytes()


@async_test
async def test_agent_get_screen_renders_the_terminals_screen() -> None:
    async with core(with_terminal(agents=True, shell=("/bin/sh",))) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, "echo t-$((1+1))-ok")
        await shows(d, v, "t-2-ok")
        channel = await attached(api, d)
        result = await channel.call("agent-screen-get", {})
        assert not result.is_error and "t-2-ok" in text_of(result)


# --- security: agents, prompts, links and shell integration ------------------------------------

GO = r"""
import os, sys, tty
log = sys.argv[1]
tty.setraw(0)
os.write(1, b"t-ready\r\n")
fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
tail = b""
while data := os.read(0, 4096):
    os.write(fd, data)
    tail = (tail + data)[-2:]
    if tail == b"go":
        tail = b""
        os.write(1, b"\x1b]52;c;?\x07\x1b[c")
"""
"""A program that logs every byte it reads to ``argv[1]`` and, each time it
reads ``go``, asks to read the clipboard and then for device attributes."""


def read_clipboard_permission(policy: str) -> Callable[[UserApi], None]:
    return lambda api: api.values.update(AGENT_PERMISSIONS, {Tool("agent-read-clipboard"): policy})


@pytest.mark.security
@pytest.mark.parametrize("policy", ["deny", "prompt"])
@async_test
async def test_clipboard_reads_in_an_agents_own_terminal_never_exceed_agent_read_clipboard(
        tmp_path: Path, policy: str) -> None:
    """``terminal.clipboard_read`` allows, but what an agent runs could hand
    the clipboard to it, so its own permission decides."""
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07\x1b[c", clipboard_read="allow", agents=True,
                       then=read_clipboard_permission(policy))
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        channel = await attached(api, d)
        payload(await channel.call(AGENT_SEND_KEYS, {"text": "t"}))  # starts the session's own terminal
        if policy == "prompt":
            await prompted(api)
            assert channel.label in prompt_text(api)
            client(api).prompt.cancel()
        await logged_input(log, b"\x1b[?")  # the device attributes reply, sent after the read
        await asyncio.sleep(0.2)
        got = log.read_bytes()
        assert b"\x1b]52" not in got and base64.b64encode(b"t-secret") not in got


@pytest.mark.security
@async_test
async def test_agent_input_into_the_users_terminal_caps_its_clipboard_reads(tmp_path: Path) -> None:
    script = tmp_path / "go.py"
    script.write_text(GO, encoding="utf-8")
    log = tmp_path / "go.log"
    log.write_bytes(b"")
    setup = with_terminal(agents=True, shell=(sys.executable, str(script), str(log)), clipboard_read="allow",
                          then=read_clipboard_permission("deny"))
    secret = base64.b64encode(b"t-secret")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        name, v = await new_terminal(api)
        await ready(d, v)
        await d.type("go")  # the user's own: answered, as terminal.clipboard_read allows
        await logged_input(log, secret)
        await logged_input(log, b"\x1b[?")
        channel = await attached(api, d)
        payload(await channel.call(AGENT_SEND_KEYS, {"terminal": name, "text": "go"}))
        await until(lambda: log.read_bytes().count(b"\x1b[?") >= 2, timeout=WAIT)
        await asyncio.sleep(0.2)
        assert log.read_bytes().count(secret) == 1


@pytest.mark.security
@async_test
async def test_a_programs_clipboard_question_starts_on_no_so_a_stray_ret_refuses(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07", clipboard_read="prompt")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        _, v = await new_terminal(api)
        await ready(d, v)
        await prompted(api)
        active = client(api).prompt.active
        assert active is not None and [c.label for c in active.candidates] == ["no", "allow"]
        assert active.selected == 0
        await d.press("RET")  # meant for the program
        await until(lambda: client(api).prompt.active is None)
        await asyncio.sleep(0.3)
        got = log.read_bytes()
        assert b"\x1b]52" not in got and base64.b64encode(b"t-secret") not in got


@pytest.mark.security
@async_test
async def test_choosing_allow_answers_a_programs_clipboard_question(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b]52;c;?\x07", clipboard_read="prompt")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-secret"
        _, v = await new_terminal(api)
        await ready(d, v)
        await prompted(api)
        answer(api, "allow")
        await logged_input(log, base64.b64encode(b"t-secret"))


@pytest.mark.security
@needs_bash
@async_test
async def test_run_isnt_typed_into_a_running_program_that_forges_prompt_marks() -> None:
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        name = payload(await channel.call(AGENT_RUN, {"command": "true"}))["terminal"]
        forge = "printf '\\033]133;D;0\\007\\033]133;A\\007\\033]133;B\\007'; sleep 30"
        payload(await channel.call(AGENT_SEND_KEYS, {"terminal": name, "text": forge}))
        payload(await channel.call(AGENT_SEND_KEYS, {"terminal": name, "keys": "RET"}))

        async def forged() -> bool:  # the forged D ended its record, yet sleep holds the terminal
            last = records(payload(await channel.call(AGENT_HISTORY, {"terminal": name})))[-1]
            screen = payload(await channel.call(AGENT_READ_SCREEN, {"terminal": name}))
            return last["command"].startswith("printf") and last["exit_code"] == 0 and screen["running"] is True

        for _ in range(100):
            if await forged():
                break
            await asyncio.sleep(0.05)
        assert await forged()
        result = await channel.call(AGENT_RUN, {"command": "echo t-injected", "terminal": name, "timeout": 2})
        assert result.is_error and "job is running" in text_of(result), text_of(result)


@pytest.mark.security
@async_test
async def test_a_link_with_user_info_is_refused_and_a_long_one_is_shown_cut(tmp_path: Path) -> None:
    spoof = "https://example.com" + "-" * 600 + "@evil.example/"
    long = "https://example.com/" + "p" * 600
    out = f"\x1b]8;;{spoof}\x1b\\t-spoof\x1b]8;;\x1b\\\r\n\x1b]8;;{long}\x1b\\t-long\x1b]8;;\x1b\\\r\n".encode()
    setup, _ = probe(tmp_path, out)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await shows(d, v, "t-long")
        await d.press("C-\\ C-n")
        rows = str(v.buffer.text).splitlines()

        def at(text: str) -> None:
            row = next(i for i, line in enumerate(rows) if text in line)
            v.select(SelectionSet.cursor(Position(row, rows[row].index(text))))

        at("t-spoof")
        with pytest.raises(ValueError, match="user info"):
            await api.commands.run(terminal_link_open, view=v)
        assert client(api).prompt.active is None
        at("t-long")
        task = asyncio.create_task(api.commands.run(terminal_link_open, view=v))
        await prompted(api)
        assert "[...]" in prompt_text(api)
        client(api).prompt.cancel()
        await finish(task)


INTEGRATION = Path(".cache/kelpye/shell-integration/v1")


@pytest.mark.security
@needs_bash
@async_test
async def test_shell_integration_refuses_a_symlinked_wrapper_and_writes_nothing_through_it(tmp_path: Path) -> None:
    base = Path.home() / INTEGRATION
    base.mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.write_text("t-original", encoding="utf-8")
    (base / "kelpye.bash").symlink_to(victim)
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        assert (await channel.call(AGENT_RUN, {"command": "true"})).is_error  # no shell integration
    assert victim.read_text(encoding="utf-8") == "t-original"


@pytest.mark.security
@needs_bash
@async_test
async def test_shell_integration_makes_its_directories_private_whatever_existed() -> None:
    home = Path.home()
    loose = home / INTEGRATION.parent
    loose.mkdir(parents=True)
    loose.chmod(0o777)
    async with core(bash_agents()) as (api, d):
        channel = await attached(api, d)
        payload(await channel.call(AGENT_RUN, {"command": "true"}))
    base = home / INTEGRATION
    for directory in (home / ".cache/kelpye", loose, base, base / "zsh"):
        assert directory.stat().st_mode & 0o777 == 0o700, directory
    for f in (base / "kelpye.bash", base / "zsh/.zshenv"):
        assert f.stat().st_mode & 0o777 == 0o600, f


# --- links: Ctrl/Cmd-click and terminal-link-open ------------------------------------------------
#
# Files to open live in ``tmp_path / "w"`` (``files``), apart from the probe's own. Most tests set
# ``open_file_in = "right"`` so the terminal's View stays drawn after a file opens.

LINK_MODS = [pytest.param(Mod.CTRL, id="ctrl"), pytest.param(Mod.SUPER, id="cmd")]
RIGHT = {"open_file_in": "right"}
ELSEWHERE = "t-elsewhere.example"  # a host that is neither empty, localhost nor this machine


def files(tmp_path: Path, *names: str, under: str = "w") -> Path:
    """``tmp_path / under`` with each name a 3-line file, or a directory if it ends in ``/``."""
    base = tmp_path / under
    base.mkdir(exist_ok=True)
    for name in names:
        if name.endswith("/"):
            (base / name).mkdir()
        else:
            (base / name).write_text(f"{name} one\n{name} two\n{name} three\n", encoding="utf-8")
    return base


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(str(path)))


def osc8(target: str, text: str) -> bytes:
    return f"\x1b]8;;{target}\x1b\\{text}\x1b]8;;\x1b\\".encode()


def cell_of(d: Driver, v: View, text: str) -> tuple[int, int]:
    """Where the View draws ``text``, from the top-left of its text area. In
    the TERMINAL Key State that is the screen's cell, as
    ``agent-terminal-screen-read`` counts it."""
    for row, line in enumerate(lines(d, v)):
        if text in line:
            return row, line.index(text)
    raise AssertionError(f"{text!r} isn't drawn in {lines(d, v)}")


async def click_on(d: Driver, v: View, text: str, mods: Mod = Mod.CTRL) -> None:
    """Press and release mouse 1 with ``mods`` on the second character of ``text`` as drawn."""
    vf = d.view_frame(v.id)
    assert vf is not None
    row, col = cell_of(d, v, text)
    at = (vf.area.top + row, vf.area.left + vf.gutter_width + col + 1)
    await d.send(Mouse(MouseKind.PRESS, *at, button=1, mods=mods))
    await d.send(Mouse(MouseKind.RELEASE, *at, button=1, mods=mods))


async def open_link_at(api: PluginApi, d: Driver, v: View, text: str, **args: Any) -> Any:
    """Run ``terminal-link-open`` with the screen cell of ``text``'s second character."""
    row, col = cell_of(d, v, text)
    return await asyncio.wait_for(api.commands.run(terminal_link_open.with_args(row=row, col=col, **args)), WAIT)


async def opened(api: PluginApi, at: Location) -> Buffer:
    """Wait until a Buffer is open for ``at``."""
    await until(lambda: api.buffers.find(at) is not None)
    found = api.buffers.find(at)
    assert found is not None
    return found


@pytest.mark.parametrize("mods", LINK_MODS)
@async_test
async def test_clicking_a_path_with_ctrl_or_cmd_opens_it_at_its_line_without_asking(
    tmp_path: Path, mods: Mod
) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"see t-open.txt:2 here\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        await click_on(d, v, "t-open.txt", mods)
        b = await opened(api, local(w / "t-open.txt"))
        active = client(api).view
        assert active.buffer is b and active is not v
        assert active.selections.main.head.line == 1
        assert client(api).prompt.active is None
        assert LIVE_INPUT in v.types and v.buffer.type == TERMINAL


@pytest.mark.parametrize("mods", LINK_MODS)
@async_test
async def test_clicking_a_path_with_ctrl_or_cmd_in_copy_mode_opens_it(tmp_path: Path, mods: Mod) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"see t-open.txt:3 here\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        await d.press("C-\\ C-n")
        assert NORMAL in v.types
        await click_on(d, v, "t-open.txt", mods)
        b = await opened(api, local(w / "t-open.txt"))
        assert client(api).view.buffer is b
        assert client(api).view.selections.main.head.line == 2


@pytest.mark.security
@async_test
async def test_a_ctrl_click_never_reaches_a_program_that_asked_for_the_mouse(tmp_path: Path) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, log = probe(tmp_path, b"\x1b[?1000h\x1b[?1006ht-open.txt\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        await click_on(d, v, "t-open.txt", Mod.CTRL)
        await opened(api, local(w / "t-open.txt"))
        await click_on(d, v, "t-ready", Mod.NONE)  # a plain click still reaches it
        await logged_input(log, b"\x1b[<0;")
        assert set(re.findall(rb"\x1b\[<(\d+);", log.read_bytes())) == {b"0"}, log.read_bytes()


@async_test
async def test_a_click_in_an_unfocused_terminal_that_asked_for_the_mouse_focuses_it_and_reaches_it(
    tmp_path: Path,
) -> None:
    setup, log = probe(tmp_path, b"\x1b[?1000h\x1b[?1006h")
    async with core(setup) as (api, d):
        assert d is not None
        layout = client(api).layout
        _, v = await new_terminal(api)
        other = layout.open(api.buffers.create("t-blank"), beside=v)
        await ready(d, v)
        assert layout.active is other
        await click_on(d, v, "t-ready", Mod.NONE)
        assert layout.active is v
        await logged_input(log, b"\x1b[<0;")


@async_test
async def test_a_click_in_an_unfocused_terminal_opens_from_that_terminal(tmp_path: Path) -> None:
    a = files(tmp_path, "t-which.txt", under="a")
    b = files(tmp_path, "t-which.txt", under="b")
    setup, _ = probe(tmp_path, b"t-which.txt\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        layout = client(api).layout
        _, first = await new_terminal(api, cwd=str(a))
        # Active, and not showing the first terminal: a stale Frame of it would satisfy ``ready`` early.
        layout.open(api.buffers.create("t-blank"), beside=first)
        _, second = await new_terminal(api, cwd=str(b))
        await ready(d, first)
        await ready(d, second)
        layout.focus(first)
        await click_on(d, second, "t-which.txt")
        await opened(api, local(b / "t-which.txt"))
        assert api.buffers.find(local(a / "t-which.txt")) is None


@pytest.mark.parametrize(("name", "error"), [("t-missing.txt", FileNotFoundError), ("t-dir", IsADirectoryError)])
@async_test
async def test_a_missing_file_or_a_directory_raises_and_opens_nothing(
    tmp_path: Path, name: str, error: type[Exception]
) -> None:
    w = files(tmp_path, "t-dir/")
    setup, _ = probe(tmp_path, f"see {name} here\r\n".encode(), **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        views = len(client(api).layout.views())
        with pytest.raises(error):
            await open_link_at(api, d, v, name)
        assert api.buffers.find(local(w / name)) is None
        assert len(client(api).layout.views()) == views


@async_test
async def test_clicking_a_missing_file_says_so_in_the_echo_area(tmp_path: Path) -> None:
    w = files(tmp_path)
    setup, _ = probe(tmp_path, b"see t-missing.txt here\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        await click_on(d, v, "t-missing.txt")
        await until(lambda: "t-missing.txt" in d.echo())
        assert api.buffers.find(local(w / "t-missing.txt")) is None
        assert client(api).view is v


@pytest.mark.parametrize(
    "host", [pytest.param("", id="no-host"), "localhost", pytest.param(socket.gethostname(), id="own-hostname")])
@async_test
async def test_a_relative_path_resolves_against_the_reported_directory(tmp_path: Path, host: str) -> None:
    start = files(tmp_path, "t-rel.txt", under="start")
    there = files(tmp_path, "t-rel.txt", under="there")
    setup, _ = probe(tmp_path, f"\x1b]7;file://{host}{there}\x07t-rel.txt\r\n".encode(), **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(start))
        await ready(d, v)
        assert await open_link_at(api, d, v, "t-rel.txt") == local(there / "t-rel.txt").uri()
        assert api.buffers.find(local(start / "t-rel.txt")) is None


@async_test
async def test_a_relative_path_resolves_against_the_start_directory_when_none_was_reported(tmp_path: Path) -> None:
    start = files(tmp_path, "t-rel.txt", under="start")
    setup, _ = probe(tmp_path, b"t-rel.txt\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(start))
        await ready(d, v)
        assert await open_link_at(api, d, v, "t-rel.txt") == local(start / "t-rel.txt").uri()


@pytest.mark.security
@async_test
async def test_plain_paths_are_refused_while_the_reported_directory_is_on_another_machine(tmp_path: Path) -> None:
    start = files(tmp_path, "t-rel.txt", "t-abs.txt", under="start")
    out = f"\x1b]7;file://{ELSEWHERE}{start}\x07t-rel.txt {start / 't-abs.txt'}\r\n".encode()
    setup, _ = probe(tmp_path, out, **RIGHT)
    async with core(setup, hello=WIDE) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(start))
        await ready(d, v)
        for text in ("t-rel.txt", "t-abs.txt"):
            with pytest.raises(ValueError):
                await open_link_at(api, d, v, text)
        assert api.buffers.find(local(start / "t-rel.txt")) is None
        assert api.buffers.find(local(start / "t-abs.txt")) is None


@pytest.mark.security
@async_test
async def test_an_osc8_file_link_whose_text_names_its_target_opens_without_asking(tmp_path: Path) -> None:
    w = files(tmp_path, "t-real.txt")
    setup, _ = probe(tmp_path, osc8((w / "t-real.txt").as_uri(), "t-real.txt") + b"\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(tmp_path))
        await ready(d, v)
        await click_on(d, v, "t-real.txt")
        await opened(api, local(w / "t-real.txt"))
        assert client(api).prompt.active is None


@pytest.mark.security
@async_test
async def test_an_osc8_file_link_whose_text_doesnt_name_it_asks_and_cancelling_opens_nothing(tmp_path: Path) -> None:
    w = files(tmp_path, "t-real.txt", "t-shown.txt")
    setup, _ = probe(tmp_path, osc8((w / "t-real.txt").as_uri(), "t-shown.txt") + b"\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        row, col = cell_of(d, v, "t-shown.txt")
        task = asyncio.create_task(api.commands.run(terminal_link_open.with_args(row=row, col=col)))
        await prompted(api)
        assert "t-real.txt" in prompt_text(api)
        client(api).prompt.cancel()
        assert await asyncio.wait_for(task, WAIT) == ""
        assert api.buffers.find(local(w / "t-real.txt")) is None
        assert api.buffers.find(local(w / "t-shown.txt")) is None


@pytest.mark.security
@async_test
async def test_an_osc8_file_link_naming_another_host_is_refused(tmp_path: Path) -> None:
    w = files(tmp_path, "t-real.txt")
    setup, _ = probe(tmp_path, osc8(f"file://{ELSEWHERE}{w / 't-real.txt'}", "t-real.txt") + b"\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        with pytest.raises(ValueError):
            await open_link_at(api, d, v, "t-real.txt")
        assert client(api).prompt.active is None
        assert api.buffers.find(local(w / "t-real.txt")) is None


async def stale_copy_mode(api: PluginApi, d: Driver, w: Path, fmt: str, arg: str, shown: str) -> View:
    """A ``/bin/sh`` terminal in ``w`` that runs ``printf 'fmt\\n' arg``, drawing the line
    ``shown``, then clears the screen. Returns its View in copy mode, entered before the
    clear, with point on that line; the clear has happened since. ``arg`` keeps the typed
    command line from drawing ``shown`` itself."""
    name, v = await new_terminal(api, cwd=str(w))
    other = client(api).layout.split(v, focus=False)
    line = f"printf '{fmt}\\n' {arg}; sleep 2; printf '\\033[H\\033[2J'; echo t-cle''ared\r"
    await api.commands.run(terminal__input.with_args(text=line, terminal=name))
    await shows(d, v, f"^{re.escape(shown)}$")
    await d.press("C-\\ C-n")
    rows = [r.rstrip() for r in str(v.buffer.text).splitlines()]
    assert shown in rows, "copy mode started after the clear"
    v.select(SelectionSet.cursor(Position(rows.index(shown), 1)))
    await shows(d, other, "^t-cleared$")
    return v


@async_test
async def test_a_plain_path_in_a_stale_copy_mode_screen_resolves_from_its_text(tmp_path: Path) -> None:
    w = files(tmp_path, "t-stale.txt")
    async with core(sh(**RIGHT)) as (api, d):
        assert d is not None
        v = await stale_copy_mode(api, d, w, "t-st%s", "ale.txt", "t-stale.txt")
        got = await asyncio.wait_for(api.commands.run(terminal_link_open, view=v), WAIT)
        assert got == local(w / "t-stale.txt").uri()


@pytest.mark.security
@async_test
async def test_an_osc8_link_in_a_stale_copy_mode_screen_raises(tmp_path: Path) -> None:
    w = files(tmp_path, "t-stale.txt")
    target = (w / "t-stale.txt").as_uri()
    async with core(sh(**RIGHT)) as (api, d):
        assert d is not None
        fmt = f"\\033]8;;{target}\\033\\\\t-li%s\\033]8;;\\033\\\\"  # printf: ESC ] 8 ;; target ST ...
        v = await stale_copy_mode(api, d, w, fmt, "nk", "t-link")
        with pytest.raises(ValueError, match="changed"):
            await api.commands.run(terminal_link_open, view=v)
        assert api.buffers.find(local(w / "t-stale.txt")) is None


@async_test
async def test_row_and_col_name_a_live_screen_cell_and_the_files_uri_is_returned(tmp_path: Path) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"see t-open.txt:3 here\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        assert LIVE_INPUT in v.types
        assert await open_link_at(api, d, v, "t-open.txt") == local(w / "t-open.txt").uri()
        assert client(api).view.selections.main.head.line == 2


@async_test
async def test_without_row_and_col_in_live_input_it_raises(tmp_path: Path) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"t-open.txt\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        with pytest.raises(ValueError):
            await api.commands.run(terminal_link_open, view=v)
        assert api.buffers.find(local(w / "t-open.txt")) is None


@async_test
async def test_the_terminal_arg_names_the_terminal_from_any_view(tmp_path: Path) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"t-open.txt\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        name, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        row, col = cell_of(d, v, "t-open.txt")
        elsewhere = client(api).layout.open(api.buffers.create("t-elsewhere"), beside=v)
        got = await asyncio.wait_for(
            api.commands.run(terminal_link_open.with_args(row=row, col=col, terminal=name), view=elsewhere), WAIT)
        assert got == local(w / "t-open.txt").uri()
        assert client(api).view.buffer.location == local(w / "t-open.txt")


@pytest.mark.security
@async_test
async def test_a_plain_text_url_asks_first_and_declining_returns_nothing(tmp_path: Path) -> None:
    setup, _ = probe(tmp_path, b"see https://example.com/t-page.\r\n", **RIGHT)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        views = len(client(api).layout.views())
        row, col = cell_of(d, v, "https://")
        task = asyncio.create_task(api.commands.run(terminal_link_open.with_args(row=row, col=col)))
        await prompted(api)
        assert "https://example.com/t-page" in prompt_text(api)
        client(api).prompt.cancel()
        assert await asyncio.wait_for(task, WAIT) == ""
        assert len(client(api).layout.views()) == views


PLACEMENT_SHAPES: dict[str, Callable[[View, View], Any]] = {
    "tab": lambda v, new: (Mode.TABBED, (v.id, new.id)),
    "right": lambda v, new: (Mode.SPLIT_H, (v.id, new.id)),
    "below": lambda v, new: (Mode.SPLIT_V, (v.id, new.id)),
    "left": lambda v, new: (Mode.SPLIT_H, (new.id, v.id)),
    "above": lambda v, new: (Mode.SPLIT_V, (new.id, v.id)),
}


def shape(node: Any) -> Any:
    """The Layout tree as nested (mode, children) tuples of ViewIds."""
    if isinstance(node, Leaf):
        return node.view
    return (node.mode, tuple(shape(c) for c in node.children))


def around(node: Any, *views: str) -> Any:
    """``shape`` of the smallest Container holding every one of ``views``,
    keeping only them: the bufferline Plugin's bar may share it."""
    while True:
        inner = next((c for c in node.children if not isinstance(c, Leaf) and set(views) <= set(leaves(c))), None)
        if inner is None:
            return (node.mode, tuple(shape(c) for c in node.children if set(leaves(c)) & set(views)))
        node = inner


def leaves(node: Any) -> list[str]:
    return [node.view] if isinstance(node, Leaf) else [x for c in node.children for x in leaves(c)]


def test_open_file_in_defaults_to_tab() -> None:
    assert OPEN_FILE_IN.default == "tab"


@pytest.mark.parametrize("placement", [*PLACEMENT_SHAPES, "replace"])
@async_test
async def test_open_file_in_places_the_file_and_focuses_it(tmp_path: Path, placement: str) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"t-open.txt\r\n", open_file_in=placement)
    async with core(setup) as (api, d):
        assert d is not None
        layout = client(api).layout
        main = layout.recent_view()
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        views = len(layout.views())
        await open_link_at(api, d, v, "t-open.txt")
        new = layout.active
        assert new.buffer.location == local(w / "t-open.txt")
        assert layout.region_of(new) is Region.MAIN
        if placement == "replace":
            assert new is main and len(layout.views()) == views
        else:
            assert around(layout.root, main.id, new.id) == PLACEMENT_SHAPES[placement](main, new)


@async_test
async def test_a_file_already_shown_in_the_layout_is_focused_not_opened_again(tmp_path: Path) -> None:
    w = files(tmp_path, "t-open.txt")
    setup, _ = probe(tmp_path, b"t-open.txt:2\r\n")
    async with core(setup) as (api, d):
        assert d is not None
        layout = client(api).layout
        _, v = await new_terminal(api, cwd=str(w))
        await ready(d, v)
        b = await api.buffers.open(local(w / "t-open.txt"))
        shown = layout.open(b, beside=v, side=Direction.DOWN, focus=False)
        before = shape(layout.root)
        await open_link_at(api, d, v, "t-open.txt")
        assert layout.active is shown
        assert shape(layout.root) == before
        assert shown.selections.main.head.line == 1
