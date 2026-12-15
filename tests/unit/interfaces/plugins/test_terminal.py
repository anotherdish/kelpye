"""The bundled ``terminal`` Plugin (interfaces/plugins/terminal.py): terminal
Buffers on a real local Host, their Key States, copy mode, lifetime, the
policy over what programs send, and the terminal Agent Tools.

Every test runs ``system_init`` (for evil, the SPC leader, editing's
``kill-buffer`` and the agent Plugin) and then enables ``TerminalPlugin``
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
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.config.scope import directory
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, INITIAL_KEY_STATE, VIEW_TITLE
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.plugins.evil import NORMAL, VISUAL
from kelpye.interfaces.plugins.terminal import (
    AGENT_HISTORY,
    AGENT_READ_SCREEN,
    AGENT_RUN,
    AGENT_SEND_KEYS,
    BINDINGS,
    CLIPBOARD_READ,
    CLIPBOARD_WRITE,
    COPY_MODE_KEYS,
    ENV,
    MAX_CLIPBOARD_BYTES,
    MAX_TITLE,
    PLUGIN,
    SCROLLBACK_LINES,
    SETTINGS,
    SHELL,
    SHELL_INTEGRATION,
    AGENT_OUTPUT_MAX,
    TERMINAL,
    TERMINAL_COPY_MODE,
    TERMINAL_INPUT,
    TERMINAL_KEYS,
    TERMINAL_NEW,
    TERMINAL_OPEN_LINK,
    TERMINAL_PASTE,
    TERMINAL_RESTART,
    TERMINAL_TYPE,
    CommandRecord,
)
from kelpye.interfaces.runtime.agent import AgentTool
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import AgentChannel, TextContent, ToolResult
from kelpye.interfaces.ui.client import Clipboard
from kelpye.interfaces.ui.embed import Terminal
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye.interfaces.ui.view import View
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

WAIT = 5.0  # seconds any one condition may take; the whole test has harness.TIMEOUT
WIDE = dataclasses.replace(HELLO, width=240)
"""A Client wide enough that an echoed temporary path never wraps, however
deep pytest (or pytest-xdist's per-worker directories) puts ``tmp_path``."""
BASH = shutil.which("bash")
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
    """``system_init``, then ``TerminalPlugin`` with ``config``. With
    ``agents``, ``agent.permissions`` allows the Agent Tools (``allow_agents``)
    and the terminal Commands their keys run. ``then`` runs last, still as
    the user's config code."""
    cls = terminal_plugin()

    def init(api: UserApi) -> None:
        api.system_init()
        api.enable(cls, **config)
        if agents:
            allow_agents(api)
            api.values.update(AGENT_PERMISSIONS, {"terminal-*": "allow"})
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
    name = await api.commands.run(TERMINAL_NEW, **args)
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
    """``agent-terminal-history``'s ``{"records": [...]}``."""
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
async def test_enabling_terminal_enables_evil_first() -> None:
    cls = terminal_plugin()
    async with core(lambda api: api.enable(cls)) as (api, _):
        assert "evil" in {p.name for p in cls.requires}
        assert api.commands.get(TERMINAL_NEW) is not None


@async_test
async def test_system_init_binds_bindings_under_the_leader() -> None:
    async with core(with_terminal()) as (api, _):
        v = client(api).view
        for keys, name in BINDINGS.items():
            got = api.keys.resolve(parse_keys(keys), v, NORMAL)
            assert isinstance(got, Bound) and got.command == name, keys
        assert parse_keys("SPC o t") in [tuple(s) for s in api.keys.where_is(TERMINAL_NEW, v, NORMAL)]
        choices = api.keys.describe(parse_keys("SPC o"), v, NORMAL)
        [t] = [c for c in choices if c.chord == parse_keys("t")[0]]
        assert t.bound is not None and t.bound.command == TERMINAL_NEW


@async_test
async def test_spc_o_t_opens_a_terminal_from_normal_state() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        v = client(api).view
        assert v.key_state == NORMAL
        await d.press("SPC o t")
        await until(lambda: client(api).view.buffer.type == TERMINAL_TYPE)
        assert client(api).view.key_state == TERMINAL


@async_test
async def test_terminal_keys_and_copy_mode_keys_are_bound_at_the_terminal_type() -> None:
    async with core(sh()) as (api, _):
        _, v = await new_terminal(api)
        assert api.settings.get(INITIAL_KEY_STATE, v) == TERMINAL
        for keys, target in TERMINAL_KEYS.items():
            name, args = (target, {}) if isinstance(target, str) else target
            got = api.keys.resolve(parse_keys(keys), v, TERMINAL)
            assert isinstance(got, Bound) and (got.command, dict(got.args)) == (name, dict(args)), keys
        for keys, name in COPY_MODE_KEYS.items():
            got = api.keys.resolve(parse_keys(keys), v, NORMAL)
            assert isinstance(got, Bound) and got.command == name, keys


@async_test
async def test_every_other_key_in_terminal_state_is_terminal_input() -> None:
    async with core(sh()) as (api, _):
        _, v = await new_terminal(api)
        for keys in ("a", "M-x", "C-x", "<up>", "TAB", "RET", "<f5>", "SPC"):
            got = api.keys.resolve(parse_keys(keys), v, TERMINAL)
            assert isinstance(got, Bound) and got.command == TERMINAL_INPUT, keys
            assert got.layer == "default", keys


@async_test
async def test_terminal_binds_nothing_outside_terminal_buffers() -> None:
    async with core(sh()) as (api, _):
        v = client(api).view
        ours = {TERMINAL_INPUT, TERMINAL_COPY_MODE, TERMINAL_RESTART, TERMINAL_OPEN_LINK, TERMINAL_PASTE}
        for keys in (*TERMINAL_KEYS, *COPY_MODE_KEYS, "M-x", "a"):
            for state in (NORMAL, TERMINAL, None):
                got = api.keys.resolve(parse_keys(keys), v, state)
                assert not (isinstance(got, Bound) and got.command in ours), (keys, state)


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
        assert v.buffer.type == TERMINAL_TYPE and v.buffer.owner == PLUGIN
        assert v.key_state == TERMINAL
        assert v.embed is not None and isinstance(v.embed.content, Terminal)


@async_test
async def test_terminal_new_shows_the_buffer_in_the_current_view() -> None:
    async with core(sh()) as (api, _):
        before = client(api).view
        count = len(client(api).layout.views())
        name = await api.commands.run(TERMINAL_NEW)
        assert client(api).view.id == before.id
        assert before.buffer.name == name
        assert len(client(api).layout.views()) == count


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
async def test_terminal_new_defaults_to_the_buffers_directory_outside_a_workspace(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "f.txt").write_text("x", encoding="utf-8")
    async with core(sh(), hello=WIDE) as (api, d):
        assert d is not None
        b = await api.buffers.open(Location.parse((plain / "f.txt").as_uri()))
        client(api).view.show(b)
        _, v = await new_terminal(api)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{plain}") + "$")


@async_test
async def test_the_shell_gets_term_colorterm_kelpye_terminal_then_terminal_env() -> None:
    env = {"T_VAR": "t-val", "COLORTERM": "t-mine"}  # terminal.env comes last, so it wins
    async with core(sh(env=env)) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await command(d, 'echo "t-env:$TERM:$COLORTERM:$KELPYE_TERMINAL:$T_VAR"')
        await shows(d, v, "t-env:xterm-256color:t-mine:1:t-val")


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
    [("C-x", b"\x18"), ("M-x", b"\x1bx"), ("<up>", b"\x1b[A"), ("TAB", b"\t"), ("a", b"a"), ("RET", b"\r")],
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
async def test_m_x_doesnt_run_the_users_binding_in_terminal_state(tmp_path: Path) -> None:
    setup, log = probe(tmp_path)
    async with core(setup) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await ready(d, v)
        await d.press("M-x")
        await logged_input(log, b"\x1bx")
        assert client(api).prompt.active is None
        assert v.key_state == TERMINAL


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
        assert v.key_state == TERMINAL


@pytest.mark.parametrize(("keys", "sent"), [("C-\\ C-\\", b"\x1c"), ("C-\\ g", b"\x07")])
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
        assert v.key_state == NORMAL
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
        assert v.key_state == NORMAL and v.key_state != VISUAL
        assert str(v.buffer.text) == before


@pytest.mark.parametrize("keys", ["i", "a", "q"])
@async_test
async def test_leaving_copy_mode_returns_to_terminal_state(keys: str) -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await d.press("C-\\ C-n")
        assert v.key_state == NORMAL
        await d.press(keys)
        assert v.key_state == TERMINAL
        await command(d, "echo t-$((2+5))-back")
        await shows(d, v, "t-7-back")


@async_test
async def test_other_views_keep_updating_during_copy_mode() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        layout = client(api).layout
        other = layout.split(v, focus=False)
        assert other.key_state == TERMINAL
        await command(d, "sleep 0.5; echo t-late-$((1+1))")
        await d.press("C-\\ C-n")
        assert v.key_state == NORMAL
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
        assert other.key_state == TERMINAL
        await command(d, "echo t-$((2+2))-again")
        await shows(d, other, "t-4-again")


@async_test
async def test_shell_exit_shows_a_final_line_and_enters_copy_mode() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        await shows(d, v, r"\S")  # the prompt
        await command(d, "exit 3")
        await until(lambda: v.key_state == NORMAL)
        assert v.embed is not None or str(v.buffer.text).strip()  # the screen stays


@needs_bash
@async_test
async def test_r_restarts_the_shell_in_the_last_reported_directory(tmp_path: Path) -> None:
    sub = tmp_path / "t-sub"
    sub.mkdir()
    async with core(with_terminal(shell=(BASH,)), hello=WIDE) as (api, d):
        assert d is not None
        _, v = await new_terminal(api, cwd=str(tmp_path))
        await command(d, f"cd {sub}")
        await command(d, "exit")
        await until(lambda: v.key_state == NORMAL)
        await d.press("r")
        await until(lambda: v.key_state == TERMINAL)
        await command(d, "echo t-cwd-$(pwd)")
        await shows(d, v, re.escape(f"t-cwd-{sub}") + "$")


@async_test
async def test_terminal_restart_is_refused_while_the_shell_runs() -> None:
    async with core(sh()) as (api, d):
        assert d is not None
        _, v = await new_terminal(api)
        pid = await shell_pid(d, v)
        with pytest.raises(Exception):
            await api.commands.run(TERMINAL_RESTART, view=v)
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
        task = asyncio.create_task(api.commands.run("kill-buffer", view=v))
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
        task = asyncio.create_task(api.commands.run("kill-buffer", view=v))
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
        await asyncio.wait_for(api.commands.run("kill-buffer", view=v), WAIT)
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
        api.at(directory(LOCAL, str(reported))).values.set(CLIPBOARD_WRITE, "allow")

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
        task = asyncio.create_task(api.commands.run(TERMINAL_OPEN_LINK, view=v))
        await prompted(api)
        assert target in prompt_text(api)
        client(api).prompt.cancel()
        await finish(task)


# --- paste --------------------------------------------------------------------------------------


@async_test
async def test_paste_is_bracketed_when_the_program_asked(tmp_path: Path) -> None:
    setup, log = probe(tmp_path, b"\x1b[?2004h")
    async with core(setup) as (api, d):
        assert d is not None
        d.clipboard = "t-one\nt-two"
        _, v = await new_terminal(api)
        await ready(d, v)
        await asyncio.wait_for(api.commands.run(TERMINAL_PASTE, view=v), WAIT)  # no question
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
        task = asyncio.create_task(api.commands.run(TERMINAL_PASTE, view=v))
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
        task = asyncio.create_task(api.commands.run(TERMINAL_PASTE, view=v))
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
        await asyncio.wait_for(api.commands.run(TERMINAL_PASTE, view=v), WAIT)
        await logged_input(log, b"t-one")
        assert b"\x1b[200~" not in log.read_bytes()


# --- Settings -----------------------------------------------------------------------------------


def test_every_setting_is_the_users_alone_and_read_at_a_directory() -> None:
    for s in SETTINGS:
        assert s.user_only and s.read_at == "directory", s.name
        assert s.name.startswith(f"{PLUGIN}."), s.name


BAD_VALUES: list[tuple[Any, Any]] = [
    (SHELL, "/bin/sh"), (SHELL, ("",)), (SHELL, ("/bin/sh", "a\0b")), (SHELL, (1,)),
    (ENV, {"A=B": "x"}), (ENV, {"": "x"}), (ENV, {"A": "x\0"}), (ENV, {"A": 1}), (ENV, ["A"]),
    (SHELL_INTEGRATION, "yes"),
    (CLIPBOARD_WRITE, "ask"), (CLIPBOARD_READ, True),
    (SCROLLBACK_LINES, -1), (SCROLLBACK_LINES, 1_000_001), (SCROLLBACK_LINES, True), (SCROLLBACK_LINES, 1.0),
    (AGENT_OUTPUT_MAX, 0), (AGENT_OUTPUT_MAX, 1_000_001),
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
        api.at(directory(LOCAL)).values.set(ENV, {"T_VAR": "t-host"})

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
    async with core(lambda api: api.enable(cls)) as (api, _):  # no system-init.py: no agent.permissions keys
        names = {t.name for t in api.extension_types(AgentTool)}
        assert {AGENT_RUN, AGENT_HISTORY, AGENT_SEND_KEYS, AGENT_READ_SCREEN} <= names
        commands = (TERMINAL_NEW, TERMINAL_INPUT, TERMINAL_PASTE, TERMINAL_RESTART, TERMINAL_OPEN_LINK)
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
        assert b is not None and b.type == TERMINAL_TYPE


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
        allow_agents(api)  # the tools; terminal-input is checked like any Command
        api.values.update(AGENT_PERMISSIONS, {TERMINAL_INPUT: "prompt"})

    setup, log = probe(tmp_path, then=then)
    async with core(setup) as (api, d):
        assert d is not None
        name, v = await new_terminal(api)
        await ready(d, v)
        channel = await attached(api, d)
        call = asyncio.create_task(channel.call(AGENT_SEND_KEYS, {"terminal": name, "text": "t-agent"}))
        await prompted(api)
        assert TERMINAL_INPUT in prompt_text(api)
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
        result = await channel.call("agent-get-screen", {})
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
    return lambda api: api.values.update(AGENT_PERMISSIONS, {"agent-read-clipboard": policy})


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
            await api.commands.run(TERMINAL_OPEN_LINK, view=v)
        assert client(api).prompt.active is None
        at("t-long")
        task = asyncio.create_task(api.commands.run(TERMINAL_OPEN_LINK, view=v))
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
