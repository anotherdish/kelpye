"""The Python Shell's internals (python_shell.py, ipython.py): stream
routing, what IPython would change in the process and what we put back,
the interrupt handler, and the history file."""

from __future__ import annotations

import builtins
import json
import signal
import stat
import sys
from pathlib import Path
from types import FrameType

import pytest

from kelpye.implementations.core import python_shell
from kelpye.implementations.core.python_shell import History, RoutingStream, add_interrupt
from kelpye.interfaces.runtime.python import INTERRUPT_SIGNAL, Stream
from tests.unit.interfaces.harness import async_test, core, editing, isolate_state


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


# --- routing ----------------------------------------------------------------------------------


class _Real:
    def __init__(self) -> None:
        self.text = ""

    def write(self, s: str) -> int:
        self.text += s
        return len(s)

    def flush(self) -> None:
        pass


def test_a_routing_stream_writes_to_the_real_stream_outside_an_evaluation() -> None:
    real = _Real()
    RoutingStream(real, "stdout").write("t-out")
    assert real.text == "t-out"


@async_test
async def test_a_task_writing_after_its_evaluation_finished_writes_to_the_real_stream(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = (
        "import asyncio\n"
        "async def later():\n"
        "    await asyncio.sleep(0.02)\n"
        "    print('t-after-finish')\n"
        "t_task = asyncio.create_task(later())\n"
    )
    async with core(editing) as (api, _):
        ev = await api.python.evaluate(code)
        await api.python.evaluate("await t_task")
        assert not any(isinstance(o, Stream) for o in ev.outputs)
        assert "t-after-finish" in capsys.readouterr().out


@async_test
async def test_an_evaluation_cant_start_another() -> None:
    async with core(editing) as (api, _):
        ev = await api.python.evaluate("await api.python.evaluate('1')")
        assert ev.status == "error" and "one at a time" in str(ev.outputs)


@async_test
async def test_completion_kinds_come_from_what_the_name_holds() -> None:
    async with core(editing) as (api, _):
        await api.python.evaluate("import os as t_mod\nclass t_cls: pass\nt_obj = 3")
        for code, kind in [("t_mo", "module"), ("t_cl", "class"), ("t_ob", "instance"), ("t_mod.pat", "module")]:
            got = await api.python.complete(code, len(code))
            assert got.matches and got.matches[0].kind == kind, code


# --- what IPython changes in the process ------------------------------------------------------


@async_test
async def test_closing_the_core_puts_back_what_the_shell_changed(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("IPYTHONDIR", raising=False)
    out, err, main = sys.stdout, sys.stderr, sys.modules["__main__"]
    async with core(editing) as (api, _):
        ev = await api.python.evaluate("import builtins, os\n'__IPYTHON__' in vars(builtins)")
        assert plain_text(ev) == "True"  # only while a cell runs
        await api.python.complete("os.path.jo", 10)
        await api.python.evaluate("%bookmark t-mark")
        assert isinstance(sys.stdout, RoutingStream)
        assert not hasattr(builtins, "__IPYTHON__") and not hasattr(builtins, "display")
        assert sys.modules["__main__"] is main
    assert (sys.stdout, sys.stderr) == (out, err)
    assert "__kelpye_repl__" not in sys.modules
    from IPython.core.interactiveshell import InteractiveShell

    assert not InteractiveShell.initialized()
    assert list(home.rglob("*")) == []


@async_test
async def test_the_ipython_profile_is_in_kelpyes_own_state_directory(state: Path) -> None:
    async with core(editing) as (api, _):
        await api.python.evaluate("1")
        profile = state / "kelpye" / "ipython"
        assert stat.S_IMODE(profile.stat().st_mode) == 0o700
        assert plain_text(await api.python.evaluate("get_ipython().profile_dir.location")) == repr(
            str(profile / "profile"))


def plain_text(ev: object) -> str:
    from kelpye.interfaces.runtime.python import Evaluation, Result

    assert isinstance(ev, Evaluation)
    [r] = [o for o in ev.outputs if isinstance(o, Result)]
    text = r.bundle["text/plain"]
    assert isinstance(text, str)
    return text


# --- INTERRUPT_SIGNAL ----------------------------------------------------------------------------


def _sentinel(signum: int, frame: FrameType | None) -> None:
    pass


@async_test
async def test_closing_the_core_puts_back_the_previous_signal_handler() -> None:
    previous = signal.signal(INTERRUPT_SIGNAL, _sentinel)
    try:
        async with core(editing):
            assert signal.getsignal(INTERRUPT_SIGNAL) is not _sentinel
        assert signal.getsignal(INTERRUPT_SIGNAL) is _sentinel
    finally:
        signal.signal(INTERRUPT_SIGNAL, previous)


def test_the_handler_is_installed_once_for_several_cores_and_asks_each() -> None:
    previous = signal.signal(INTERRUPT_SIGNAL, _sentinel)
    calls: list[str] = []
    try:
        remove_a = add_interrupt(lambda f: calls.append("a"))
        remove_b = add_interrupt(lambda f: calls.append("b"))
        handler = signal.getsignal(INTERRUPT_SIGNAL)
        assert callable(handler)
        handler(INTERRUPT_SIGNAL, None)
        assert calls == ["a", "b"]
        remove_a()
        assert signal.getsignal(INTERRUPT_SIGNAL) is handler
        remove_b()
        assert signal.getsignal(INTERRUPT_SIGNAL) is _sentinel
    finally:
        signal.signal(INTERRUPT_SIGNAL, previous)


# --- history ---------------------------------------------------------------------------------------


def test_history_is_rewritten_to_its_newest_entries_when_it_doubles(monkeypatch: pytest.MonkeyPatch,
                                                                     tmp_path: Path) -> None:
    monkeypatch.setattr(python_shell, "HISTORY_SIZE", 3)
    path = tmp_path / "dir" / "python-history"
    history = History(path)
    for n in range(7):
        history.add(f"t-{n}")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 6 and [json.loads(line) for line in lines][-3:] == ["t-4", "t-5", "t-6"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert History(path).entries() == ["t-4", "t-5", "t-6"]


def test_history_skips_lines_it_cant_read(tmp_path: Path) -> None:
    path = tmp_path / "python-history"
    path.write_text('"t-good"\nnot json\n42\n"t-also"\n', encoding="utf-8")
    assert History(path).entries() == ["t-good", "t-also"]


def test_history_refuses_to_follow_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_text("", encoding="utf-8")
    path = tmp_path / "python-history"
    path.symlink_to(target)
    History(path).add("t-code")
    assert target.read_text(encoding="utf-8") == ""
