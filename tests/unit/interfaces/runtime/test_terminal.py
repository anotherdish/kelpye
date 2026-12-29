"""``PluginApi.terminals`` on its own, with no terminal Plugin enabled."""

from __future__ import annotations

import asyncio
import base64
import sys
import time
from pathlib import Path

import pytest

from kelpye.implementations.core.agents import LiveSession
from kelpye.implementations.core.owners import acting
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent import DetachReason
from kelpye.interfaces.runtime.events import EventRecord, TerminalEnded
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.terminal import Launch, LiveTerminal, TerminalClipboard, TerminalState
from kelpye.interfaces.text.buffer_type import TERMINAL, TEXT, BufferType
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import client, until


def python(tmp_path: Path, code: str, **env: str) -> Launch:
    return Launch((sys.executable, "-u", "-c", code), Location(LOCAL, tmp_path), env)


def shown(t: LiveTerminal) -> str:
    return t.reader.text(scrollback=True) if t.reader is not None else ""


ASKS_TO_READ = """
import os, tty
tty.setraw(0)
os.write(1, b"\\x1b]52;c;?\\x07\\x1b[c")
got = b""
while not got.endswith(b"c"):
    got += os.read(0, 100)
print("t-clip" if b"]52;" in got else "t-refused", flush=True)
os.read(0, 1)
"""


def test_a_launch_does_not_show_its_environment(tmp_path: Path) -> None:
    assert "t-secret" not in repr(python(tmp_path, "", TOKEN="t-secret"))


@async_test
async def test_any_program_runs_with_its_environment_and_says_how_it_ended(tmp_path: Path) -> None:
    ended: list[tuple[str, int | None, str]] = []

    def note(r: EventRecord[TerminalEnded]) -> None:
        ended.append((r.event.buffer, r.event.exit_code, r.source))

    async with core() as (api, _):
        api.subscribe(TerminalEnded, note)
        t = await api.terminals.start(
            python(tmp_path, "import os; print('t-' + os.environ['WORD']); raise SystemExit(3)", WORD="env"), name="t")
        await until(lambda: t.state is TerminalState.ENDED and bool(ended))
        assert "t-env" in shown(t) and ended == [(t.buffer.id, 3, "core")] and t.exit_code == 3
        assert api.terminals.get(t.buffer) is t  # its Buffer stays


@async_test
async def test_only_input_makes_it_used_until_it_restarts(tmp_path: Path) -> None:
    async with core() as (api, _):
        t = await api.terminals.start(python(tmp_path, ASKS_TO_READ), name="t")
        await until(lambda: "t-refused" in shown(t))  # it read automatic replies
        assert not t.used
        t.send(b"x")
        assert t.used
        await until(lambda: t.state is TerminalState.ENDED)
        assert t.used
        await t.restart(python(tmp_path, "input()"))
        assert not t.used


@async_test
async def test_a_view_draws_it_with_no_plugin_and_types_when_live(tmp_path: Path) -> None:
    async with core() as (api, d):
        assert d is not None
        t = await api.terminals.start(python(tmp_path, "print('t-hi'); print('t-got ' + input())"), name="t")
        view = client(api).view
        view.show(t.buffer)
        await until(lambda: "t-hi" in "\n".join(d.lines(view.id)))
        assert t.reader is not None
        t.send(t.reader.encode_text("yes") + b"\r")
        await until(lambda: "t-got yes" in shown(t))


@async_test
async def test_only_a_kind_of_terminal_and_a_program_can_start(tmp_path: Path) -> None:
    async with core() as (api, _):
        with pytest.raises(ValueError):
            await api.terminals.start(python(tmp_path, ""), name="t", type=TEXT)
        with pytest.raises(ValueError):
            await api.terminals.start(Launch((), Location(LOCAL, tmp_path)), name="t")
        with pytest.raises(OSError):
            await api.terminals.start(Launch(("/no/such/program",), Location(LOCAL, tmp_path)), name="t")
        assert not api.terminals.all() and all(not b.type.is_a(TERMINAL) for b in api.buffers.all())


@pytest.mark.security
@async_test
async def test_without_a_clipboard_provider_programs_are_refused(tmp_path: Path) -> None:
    async with core() as (api, _):
        client(api).set_clipboard("t-secret")
        t = await api.terminals.start(python(tmp_path, ASKS_TO_READ), name="t")
        await until(lambda: "t-refused" in shown(t))


class Broken(TerminalClipboard):
    async def write(self, terminal: LiveTerminal, text: str) -> None:
        raise RuntimeError("t-broken")

    async def read(self, terminal: LiveTerminal) -> str | None:
        raise RuntimeError("t-broken")


@async_test
async def test_a_failing_clipboard_provider_does_not_stop_the_output(tmp_path: Path) -> None:
    def setup(api: PluginApi) -> None:
        api.in_scope(TERMINAL).provide(TerminalClipboard, Broken())

    text = base64.b64encode(b"x").decode()
    async with core(setup) as (api, _):
        t = await api.terminals.start(python(tmp_path, f"print('\\x1b]52;c;{text}\\x07'); print('t-on'); input()"),
                                      name="t")
        await until(lambda: "t-on" in shown(t))
        assert t.state is TerminalState.RUNNING


@async_test
async def test_an_ended_one_restarts_in_its_buffer(tmp_path: Path) -> None:
    async with core() as (api, _):
        t = await api.terminals.start(python(tmp_path, "print('t-one')"), name="t")
        await until(lambda: t.state is TerminalState.ENDED)
        await t.restart(python(tmp_path, "print('t-two'); input()"))
        assert t.state is TerminalState.RUNNING
        await until(lambda: "t-two" in shown(t))
        with pytest.raises(ValueError):
            await t.restart(python(tmp_path, ""))


@async_test
async def test_a_plugins_own_kind_of_terminal_is_its_alone(tmp_path: Path) -> None:
    mine = BufferType("t-mine", "mine", parent=TERMINAL, doc="x")
    async with core(lambda api: api.register_buffer_type(mine)) as (api, _):
        with api.as_owner():
            t = await api.terminals.start(python(tmp_path, "input()"), name="t", type=mine)
        assert t.buffer.type == mine
        with acting(session(api).owner), pytest.raises(PermissionError):
            await api.terminals.start(python(tmp_path, "input()"), name="t", type=mine)


@async_test
async def test_a_flood_of_output_does_not_hold_up_the_editor(tmp_path: Path) -> None:
    async with core() as (api, _):
        t = await api.terminals.start(Launch(("yes",), Location(LOCAL, tmp_path)), name="t")
        await until(lambda: "y" in shown(t))
        began = time.monotonic()
        for _i in range(20):
            await asyncio.sleep(0.01)
        assert time.monotonic() - began < 2  # over 60 s when the reader never yields


@async_test
async def test_killed_while_starting_it_never_runs(tmp_path: Path) -> None:
    async with core() as (api, _):
        t = await api.terminals.start(python(tmp_path, ""), name="t")
        await until(lambda: t.state is TerminalState.ENDED)
        again = asyncio.create_task(t.restart(python(tmp_path, "input()")))
        await until(lambda: t.state is TerminalState.STARTING)
        await t.kill()
        with pytest.raises(ValueError):
            await again
        assert t.state is TerminalState.ENDED and api.terminals.get(t.buffer) is t


@async_test
async def test_cancelling_who_asked_does_not_cancel_a_restart(tmp_path: Path) -> None:
    async with core() as (api, _):
        t = await api.terminals.start(python(tmp_path, ""), name="t")
        await until(lambda: t.state is TerminalState.ENDED)
        again = asyncio.create_task(t.restart(python(tmp_path, "input()")))
        await until(lambda: t.state is TerminalState.STARTING)
        again.cancel()
        await until(lambda: t.state is TerminalState.RUNNING)


@async_test
async def test_commands_of_an_earlier_program_are_not_found_in_the_new_ones_output(tmp_path: Path) -> None:
    code = "print('\\x1b]133;C\\x07t-out\\n\\x1b]133;D;0\\x07')"
    async with core() as (api, _):
        t = await api.terminals.start(python(tmp_path, code), name="t")
        await until(lambda: t.state is TerminalState.ENDED)
        t.take_snapshot()
        assert t.output_range(1) is not None and t.records[0].output_lines is not None
        await t.restart(python(tmp_path, code))
        await until(lambda: t.state is TerminalState.ENDED)
        t.take_snapshot()
        assert t.output_range(1) is None and t.records[0].output_lines is None
        assert t.output_range(2) is not None


# --- Agent Sessions ---------------------------------------------------------------------------------


def session(api: PluginApi) -> LiveSession:
    """A live Agent Session, without the handshake."""
    agents = api._core.agents  # type: ignore[attr-defined]
    return agents._start("t-session", "t", "1", None, Location(LOCAL, Path.home()), launched=False)  # type: ignore[no-any-return]


@async_test
async def test_a_session_that_ends_while_its_terminal_starts_leaves_no_program(tmp_path: Path) -> None:
    async with core() as (api, _):
        s = session(api)
        starting = asyncio.create_task(api.terminals.start(python(tmp_path, "input()"), name="t", session=s.id))
        await until(lambda: bool(api.terminals.all()))
        [t] = api.terminals.all()
        s.end(DetachReason.DISCONNECTED)
        await asyncio.gather(starting, return_exceptions=True)
        await until(lambda: t.state is TerminalState.ENDED)
        with pytest.raises(ValueError):
            await api.terminals.start(python(tmp_path, "input()"), name="t", session=s.id)


@pytest.mark.security
@async_test
async def test_starting_restarting_or_typing_marks_it_as_driven_even_after_the_session_ended(tmp_path: Path) -> None:
    async with core() as (api, _):
        s = session(api)
        restarted = await api.terminals.start(python(tmp_path, ""), name="t")
        await until(lambda: restarted.state is TerminalState.ENDED)
        with acting(s.owner):
            await restarted.restart(python(tmp_path, "input()"))
        assert restarted.agents == {s.label}
        with acting(s.owner):
            started = await api.terminals.start(python(tmp_path, "input()"), name="t")
        assert started.agents == {s.label} and started.started_by == s.label
        typed = await api.terminals.start(python(tmp_path, "input()"), name="t")
        s.end(DetachReason.DISCONNECTED)
        with acting(s.owner):  # a task it left behind
            typed.send(b"x")
        assert typed.agents == {s.label}


@pytest.mark.security
@async_test
async def test_an_agent_cannot_move_a_terminals_directory_and_its_view_goes_with_it(tmp_path: Path) -> None:
    async with core() as (api, _):
        s = session(api)
        t = await api.terminals.start(python(tmp_path, "input()"), name="t")
        layout = client(api).layout
        with acting(s.owner):
            with pytest.raises(PermissionError):
                api.buffers.set_directory(t.buffer, Location(LOCAL, Path("/")))
            view = layout.place(t.buffer, "right", beside=client(api).view)
        s.end(DetachReason.DISCONNECTED)
        assert view not in layout.views() and t.state is TerminalState.RUNNING
