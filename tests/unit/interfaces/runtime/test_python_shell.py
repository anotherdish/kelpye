"""Interface contract for the Python Shell (runtime/python.py): the core's
one in-process IPython, reached as ``PluginApi.python``. Evaluations,
their outputs, numbering and order, actors and Causes, ``check``,
``complete``, ``cancel``, ``watch``, ``history``, the namespace across a
Reload, and ``INTERRUPT_SIGNAL``. An agent's evaluating is checked as the
``agent-repl-*`` Agent Permissions (``test_agent_permissions.py``, ``test_repl.py``).
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import signal
import stat
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.events import Event, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.python import (
    INTERRUPT_SIGNAL,
    NAMESPACE,
    Display,
    Evaluation,
    EvaluationFinished,
    EvaluationStarted,
    Failure,
    PythonShell,
    Result,
    Stream,
)
from tests.unit.interfaces.harness import (
    async_test,
    core,
    editing,
    isolate_state,
    logged,
    no_installed_plugins,
    register,
    view,
)
from tests.unit.interfaces.runtime.trace_harness import named
from tests.unit.interfaces.ui.test_read_embed import PNG
from tests.unit.interfaces.ui.ui_helpers import client

ESCAPE = re.compile(r"\x1b")

EMIT = """
from dataclasses import dataclass
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.events import Event, EventRecord

@dataclass(frozen=True, kw_only=True)
class TPing(Event):
    n: int = 0

api.emit(TPing(scope=GLOBAL_PATH, n=7))
"""


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


def shell(api: PluginApi) -> PythonShell:
    return api.python


def result(ev: Evaluation) -> Result | None:
    found = [o for o in ev.outputs if isinstance(o, Result)]
    assert len(found) <= 1, ev
    return found[0] if found else None


def plain(ev: Evaluation) -> str:
    r = result(ev)
    assert r is not None, ev
    text = r.bundle["text/plain"]
    assert isinstance(text, str)
    return text


def streamed(ev: Evaluation, name: str = "stdout") -> str:
    return "".join(o.text for o in ev.outputs if isinstance(o, Stream) and o.name == name)


def failure(ev: Evaluation) -> Failure:
    [f] = [o for o in ev.outputs if isinstance(o, Failure)]
    return f


def pings(api: PluginApi) -> list[EventRecord[Event]]:
    return [r for r in api.events.recent(limit=10**6) if type(r.event).__name__ == "TPing"]


async def seen(api: PluginApi, pred: Callable[[Evaluation], bool]) -> Evaluation:
    """The first Evaluation ``watch`` gives that matches ``pred``."""

    async def look() -> Evaluation:
        async for ev in shell(api).watch():
            if pred(ev):
                return ev
        raise AssertionError("watch ended")

    return await asyncio.wait_for(look(), 5)


async def running(api: PluginApi, code: str) -> Evaluation:
    return await seen(api, lambda ev: ev.code == code and ev.status == "running")


# --- evaluating ---------------------------------------------------------------------------


@async_test
async def test_evaluate_returns_an_ok_evaluation_with_the_value_as_text_plain() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1 + 1")
        assert (ev.code, ev.status) == ("1 + 1", "ok")
        assert plain(ev) == "2"


@async_test
async def test_a_plugins_evaluation_has_the_plugin_as_actor_and_no_label() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1")
        assert (ev.actor, ev.label) == ("user", None)


@async_test
async def test_evaluations_are_numbered_from_one() -> None:
    async with core(editing) as (api, _):
        first = await shell(api).evaluate("1")
        second = await shell(api).evaluate("2")
        assert (first.number, second.number) == (1, 2)


@async_test
async def test_evaluations_run_one_at_a_time_first_in_first_out() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("import asyncio\norder = []")
        slow = asyncio.create_task(shell(api).evaluate("await asyncio.sleep(0.05)\norder.append(1)"))
        await running(api, "await asyncio.sleep(0.05)\norder.append(1)")
        fast = await shell(api).evaluate("order.append(2)")
        assert slow.done() and fast.status == "ok"
        assert plain(await shell(api).evaluate("order")) == "[1, 2]"


@async_test
async def test_a_queued_evaluation_shows_as_queued() -> None:
    async with core(editing) as (api, _):
        slow = asyncio.create_task(shell(api).evaluate("import asyncio\nawait asyncio.sleep(0.1)"))
        await running(api, "import asyncio\nawait asyncio.sleep(0.1)")
        queued = asyncio.create_task(shell(api).evaluate("'queued-cell'"))
        await seen(api, lambda ev: ev.code == "'queued-cell'" and ev.status == "queued")
        await slow
        assert (await queued).status == "ok"


@async_test
async def test_top_level_await_runs_on_the_cores_event_loop() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("import asyncio\nawait asyncio.sleep(0)\nid(asyncio.get_running_loop())")
        assert plain(ev) == str(id(asyncio.get_running_loop()))


@async_test
async def test_a_value_of_none_gives_no_result() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("None")
        assert ev.status == "ok" and result(ev) is None


@async_test
async def test_a_trailing_semicolon_gives_no_result() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1 + 1;")
        assert ev.status == "ok" and result(ev) is None


# --- outputs ------------------------------------------------------------------------------


@async_test
async def test_stdout_and_stderr_are_the_evaluations_stream_outputs() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("import sys\nprint('to-out')\nprint('to-err', file=sys.stderr)")
        assert streamed(ev, "stdout") == "to-out\n"
        assert streamed(ev, "stderr") == "to-err\n"


@async_test
async def test_output_of_a_task_the_evaluation_starts_is_its_own() -> None:
    code = (
        "import asyncio\n"
        "async def child():\n"
        "    await asyncio.sleep(0.01)\n"
        "    print('from-child')\n"
        "await asyncio.create_task(child())\n"
    )
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate(code)
        assert "from-child" in streamed(ev)


@async_test
async def test_writes_from_outside_an_evaluation_go_where_they_always_went(
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with core(editing) as (api, _):
        evaluating = asyncio.create_task(shell(api).evaluate("import asyncio\nawait asyncio.sleep(0.1)\nprint('inside')"))
        await running(api, "import asyncio\nawait asyncio.sleep(0.1)\nprint('inside')")
        print("t-outside-write")
        ev = await evaluating
        assert "t-outside-write" not in streamed(ev) and streamed(ev) == "inside\n"
        assert "t-outside-write" in capsys.readouterr().out


@async_test
async def test_output_from_a_previous_evaluations_task_isnt_the_next_ones() -> None:
    code = (
        "import asyncio\n"
        "async def later():\n"
        "    await asyncio.sleep(0.02)\n"
        "    print('from-earlier-task')\n"
        "t_task = asyncio.create_task(later())\n"
    )
    async with core(editing) as (api, _):
        await shell(api).evaluate(code)
        ev = await shell(api).evaluate("await asyncio.sleep(0.1)\nprint('next')")
        assert streamed(ev) == "next\n"


@async_test
async def test_display_gives_a_display_output_with_every_mime_type() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("from IPython.display import HTML, display\ndisplay(HTML('<b>t-bold</b>'))")
        [shown] = [o for o in ev.outputs if isinstance(o, Display)]
        assert "text/plain" in shown.bundle
        assert "<b>t-bold</b>" in str(shown.bundle["text/html"])
        assert result(ev) is None


@async_test
async def test_a_rich_result_carries_text_plain_and_its_other_types() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("from IPython.display import HTML\nHTML('<i>t-it</i>')")
        r = result(ev)
        assert r is not None and "text/plain" in r.bundle
        assert "<i>t-it</i>" in str(r.bundle["text/html"])


@async_test
async def test_an_image_ipython_gives_as_base64_text_is_bytes() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate(f"from IPython.display import Image, display\ndisplay(Image({PNG!r}))")
        [shown] = [o for o in ev.outputs if isinstance(o, Display)]
        assert shown.bundle["image/png"] == PNG


@async_test
async def test_an_image_that_isnt_valid_base64_is_left_out() -> None:
    code = "class TBad:\n    def _repr_png_(self):\n        return 'not base64!'\nTBad()"
    async with core(editing) as (api, _):
        r = result(await shell(api).evaluate(code))
        assert r is not None and "image/png" not in r.bundle and "TBad" in str(r.bundle["text/plain"])


@async_test
async def test_a_matplotlib_figure_shows_as_a_png_without_setup() -> None:
    # Found, not imported: matplotlib_inline hooks into the shell open when it is first imported.
    if importlib.util.find_spec("matplotlib") is None or importlib.util.find_spec("matplotlib_inline") is None:
        pytest.skip("needs matplotlib and matplotlib_inline")
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("import matplotlib.pyplot as plt\nplt.plot([1, 3, 2]);")
        [shown] = [o for o in ev.outputs if isinstance(o, Display)]
        assert isinstance(shown.bundle["image/png"], bytes) and shown.bundle["image/png"].startswith(b"\x89PNG")
        r = result(await shell(api).evaluate("fig, ax = plt.subplots()\nfig"))
        assert r is not None and isinstance(r.bundle["image/png"], bytes)


@async_test
async def test_the_shell_refuses_a_gui_event_loop() -> None:
    pytest.importorskip("matplotlib")
    async with core(editing) as (api, _):
        backend = plain(await shell(api).evaluate("import matplotlib\nmatplotlib.get_backend(auto_select=False)"))
        for code in ("%matplotlib qt", "get_ipython().enable_gui('tk')"):
            ev = await shell(api).evaluate(code)
            assert ev.status == "error" and "can't run a GUI event loop" in streamed(ev, "stderr")
        assert plain(await shell(api).evaluate("matplotlib.get_backend(auto_select=False)")) == backend


@async_test
async def test_an_exception_is_a_failure_output_not_raised() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1 / 0")
        assert ev.status == "error" and result(ev) is None
        f = failure(ev)
        assert f.ename == "ZeroDivisionError" and "division by zero" in f.evalue
        assert f.traceback


@async_test
async def test_a_failures_traceback_has_no_terminal_escapes() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("def t_boom():\n    raise ValueError('t-bad')\nt_boom()")
        f = failure(ev)
        assert any("t_boom" in line for line in f.traceback)
        assert not any(ESCAPE.search(line) for line in f.traceback)


@async_test
async def test_a_syntax_error_is_a_failure() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1 +* 2")
        assert ev.status == "error" and failure(ev).ename == "SyntaxError"


@pytest.mark.parametrize("code", ["input()", "breakpoint()"])
@async_test
async def test_reading_input_fails_with_stdin_not_implemented(code: str) -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate(code)
        assert ev.status == "error" and failure(ev).ename == "StdinNotImplementedError"


# --- check and complete -------------------------------------------------------------------


@pytest.mark.parametrize("code", ["x = 1", "print('hi')", "for i in range(2):\n    pass\n"])
@async_test
async def test_check_says_complete_code_is_complete(code: str) -> None:
    async with core(editing) as (api, _):
        assert shell(api).check(code)[0] == "complete"


@pytest.mark.parametrize(
    ("code", "indent"),
    [("def f():", 4), ("x = (", 0), ("for i in range(3):\n    if i:", 8)],
)
@async_test
async def test_check_says_unfinished_code_is_incomplete_with_the_next_indent(code: str, indent: int) -> None:
    async with core(editing) as (api, _):
        assert shell(api).check(code) == ("incomplete", indent)


@pytest.mark.parametrize("code", ["1 +* 2", ")"])
@async_test
async def test_check_says_broken_code_is_invalid(code: str) -> None:
    async with core(editing) as (api, _):
        assert shell(api).check(code)[0] == "invalid"


@async_test
async def test_complete_matches_names_from_the_live_namespace() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("t_zebra_value = 1")
        got = await shell(api).complete("t_zeb", 5)
        assert (got.start, got.end) == (0, 5)
        assert "t_zebra_value" in [m.text for m in got.matches]


@async_test
async def test_complete_offsets_count_code_points() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("t_zebra_value = 1")
        code = "s = 'é😀' + str(t_zeb"
        got = await shell(api).complete(code, len(code))
        assert (got.start, got.end) == (len(code) - 5, len(code))
        assert "t_zebra_value" in [m.text for m in got.matches]


@async_test
async def test_complete_gives_each_match_a_kind() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("def t_fun_one(): pass")
        got = await shell(api).complete("t_fun_o", 7)
        [match] = [m for m in got.matches if m.text == "t_fun_one"]
        assert match.kind == "function"


# --- cancelling ---------------------------------------------------------------------------


@async_test
async def test_cancel_ends_a_running_evaluation_cancelled() -> None:
    code = "import asyncio\nawait asyncio.sleep(30)"
    async with core(editing) as (api, _):
        task = asyncio.create_task(shell(api).evaluate(code))
        ev = await running(api, code)
        assert shell(api).cancel(ev.number) is True
        assert (await asyncio.wait_for(task, 5)).status == "cancelled"


@async_test
async def test_cancel_drops_a_queued_evaluation() -> None:
    code = "import asyncio\nawait asyncio.sleep(30)"
    async with core(editing) as (api, _):
        first = asyncio.create_task(shell(api).evaluate(code))
        blocker = await running(api, code)
        queued = asyncio.create_task(shell(api).evaluate("t_never_ran = 1"))
        waiting = await seen(api, lambda ev: ev.code == "t_never_ran = 1" and ev.status == "queued")
        assert shell(api).cancel(waiting.number) is True
        assert (await asyncio.wait_for(queued, 5)).status == "cancelled"
        shell(api).cancel(blocker.number)
        await first
        assert plain(await shell(api).evaluate("'t_never_ran' in globals()")) == "False"


@async_test
async def test_cancel_returns_false_for_a_finished_or_unknown_evaluation() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1")
        assert shell(api).cancel(ev.number) is False
        assert shell(api).cancel(999) is False


@async_test
async def test_cancelling_the_caller_cancels_the_evaluation() -> None:
    code = "import asyncio\nawait asyncio.sleep(30)"
    async with core(editing) as (api, _):
        task = asyncio.create_task(shell(api).evaluate(code))
        ev = await running(api, code)
        task.cancel()
        await seen(api, lambda e: e.number == ev.number and e.status == "cancelled")
        assert (await shell(api).evaluate("1")).status == "ok"


# --- watch --------------------------------------------------------------------------------


@async_test
async def test_watch_replays_kept_evaluations_after_since_oldest_first() -> None:
    async with core(editing) as (api, _):
        for n in range(3):
            await shell(api).evaluate(str(n))
        replay: list[Evaluation] = []
        async for ev in shell(api).watch(since=1):
            replay.append(ev)
            if len(replay) == 2:
                break
        assert [(e.number, e.status) for e in replay] == [(2, "ok"), (3, "ok")]


@async_test
async def test_watch_then_gives_each_evaluation_again_as_it_changes() -> None:
    async with core(editing) as (api, _):
        statuses: list[str] = []

        async def follow() -> None:
            async for ev in shell(api).watch():
                if ev.code == "'t-watched'":
                    statuses.append(ev.status)
                    if ev.status == "ok":
                        return

        watching = asyncio.create_task(follow())
        await asyncio.sleep(0.01)
        await shell(api).evaluate("'t-watched'")
        await asyncio.wait_for(watching, 5)
        assert statuses[-1] == "ok" and "running" in statuses


# --- the namespace and actors -------------------------------------------------------------


@pytest.mark.parametrize("name", NAMESPACE)
@async_test
async def test_the_namespace_starts_with_the_namespace_names(name: str) -> None:
    async with core(editing) as (api, _):
        assert plain(await shell(api).evaluate(f"{name!r} in globals()")) == "True"


@async_test
async def test_the_namespace_is_shared_between_evaluations() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("t_shared = 40")
        assert plain(await shell(api).evaluate("t_shared + 2")) == "42"


@async_test
async def test_what_a_cell_registers_through_api_belongs_to_the_evaluations_actor() -> None:
    code = (
        "from kelpye.interfaces.runtime.command import command\n"
        "@command('t-from-cell')\n"
        "def t_from_cell():\n"
        "    return 7\n"
        "api.register_command(t_from_cell)\n"
    )
    async with core(editing) as (api, _):
        plugin = api.child("t-plug")
        with plugin.acting():
            ev = await shell(api).evaluate(code)
        assert ev.status == "ok" and ev.actor == "user:t-plug"
        assert await api.commands.run("t-from-cell") == 7
        plugin.close()
        assert api.commands.get("t-from-cell") is None


@async_test
async def test_events_a_cell_emits_have_its_actor_as_source_and_evaluation_started_as_cause() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate(EMIT)
        [ping] = pings(api)
        assert ping.source == ev.actor
        assert ping.cause is not None
        cause = api.events.get(ping.cause)
        assert cause is not None and isinstance(cause.event, EvaluationStarted)
        assert cause.event.number == ev.number and cause.source == ev.actor


@async_test
async def test_command_runs_from_a_cell_have_evaluation_started_as_cause() -> None:
    async with core(editing) as (api, _):
        register(api, lambda: None, "t-mark")
        ev = await shell(api).evaluate("await api.commands.run('t-mark')")
        [started] = [r for r in logged(api, EvaluationStarted) if r.event.number == ev.number]
        runs = [r for r in api.events.recent(limit=10**6) if getattr(r.event, "command", None) == "t-mark"]
        assert runs and runs[0].cause == started.id


@async_test
async def test_evaluation_started_without_a_view_is_global_and_carries_no_code() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("'t-secret-code'")
        [started] = [r for r in logged(api, EvaluationStarted) if r.event.number == ev.number]
        assert started.event.scope == GLOBAL_PATH and started.source == ev.actor
        assert "t-secret-code" not in repr(started.event)


@async_test
async def test_evaluation_finished_carries_the_status() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("1 / 0")
        [finished] = [r for r in logged(api, EvaluationFinished) if r.event.number == ev.number]
        assert finished.event.status == "error"


@async_test
async def test_a_console_evaluation_runs_as_the_shells_console_owner_not_the_caller() -> None:
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate(EMIT, console=True)
        assert ev.actor != "user" and ev.label is None
        [ping] = pings(api)
        assert ping.source == ev.actor


@async_test
async def test_an_evaluation_is_profiled_as_python_eval_owned_by_its_actor_without_code() -> None:
    async with core(editing) as (api, _):
        api.profile.start()
        ev = await shell(api).evaluate("'t-profiled-code'")
        [span] = named(api, "python.eval")
        assert span.owner == ev.actor
        assert "t-profiled-code" not in repr(span.attrs)


@async_test
async def test_view_and_buffer_give_the_evaluations_view() -> None:
    async with core(editing) as (api, _):
        first = view(api)
        other = client(api).layout.split(first, focus=False)
        other.show(api.buffers.create("t-other"))
        ev = await shell(api).evaluate("(view().id, buffer().name)", view=other)
        assert plain(ev) == repr((other.id, "t-other"))


@async_test
async def test_view_defaults_to_the_most_recently_focused_view() -> None:
    async with core(editing) as (api, _):
        first = view(api)
        other = client(api).layout.split(first, focus=False)
        other.show(api.buffers.create("t-other"))
        assert plain(await shell(api).evaluate("view().id")) == repr(first.id)


@async_test
async def test_evaluation_started_has_the_views_scope() -> None:
    async with core(editing) as (api, _):
        v = view(api)
        ev = await shell(api).evaluate("1", view=v)
        [started] = [r for r in logged(api, EvaluationStarted) if r.event.number == ev.number]
        assert started.event.scope == v.scope_path


# --- Reload ---------------------------------------------------------------------------------


@async_test
async def test_the_namespace_survives_a_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)
    async with core(editing) as (api, _):
        await shell(api).evaluate("t_kept = 41")
        await api.commands.run("config-reload")
        assert plain(await shell(api).evaluate("t_kept + 1")) == "42"


@async_test
async def test_numbering_continues_across_a_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)
    async with core(editing) as (api, _):
        before = await shell(api).evaluate("1")
        await api.commands.run("config-reload")
        assert (await shell(api).evaluate("2")).number == before.number + 1


@async_test
async def test_the_first_evaluation_after_a_reload_starts_with_a_note_naming_the_init_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    no_installed_plugins(monkeypatch)
    async with core(editing) as (api, _):
        await shell(api).evaluate("1")
        await api.commands.run("config-reload")
        ev = await shell(api).evaluate("2")
        first = ev.outputs[0]
        assert isinstance(first, Stream)
        assert "*init*" in first.text or "Init Report" in first.text
        later = await shell(api).evaluate("3")
        assert not any(isinstance(o, Stream) for o in later.outputs)


@async_test
async def test_api_is_bound_again_after_a_reload(monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)
    async with core(editing) as (api, _):
        await shell(api).evaluate("1")
        await api.commands.run("config-reload")
        code = (
            "from kelpye.interfaces.runtime.command import command\n"
            "api.register_command(command('t-after-reload')(lambda: 5))\n"
        )
        assert (await shell(api).evaluate(code)).status == "ok"
        assert await api.commands.run("t-after-reload") == 5


# --- ~/.ipython and history -----------------------------------------------------------------


@async_test
async def test_nothing_under_ipython_dir_is_read_or_written(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    startup = home / ".ipython" / "profile_default" / "startup"
    startup.mkdir(parents=True)
    (startup / "00-t.py").write_text("t_startup_ran = True\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("IPYTHONDIR", raising=False)
    before = sorted(p.relative_to(home) for p in home.rglob("*"))
    async with core(editing) as (api, _):
        ev = await shell(api).evaluate("'t_startup_ran' in globals()", console=True)
        assert plain(ev) == "False"
    assert sorted(p.relative_to(home) for p in home.rglob("*")) == before


@async_test
async def test_history_is_console_code_newest_first() -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("'t-one'", console=True)
        await shell(api).evaluate("'t-not-console'")
        await shell(api).evaluate("'t-two'", console=True)
        assert list(shell(api).history())[:2] == ["'t-two'", "'t-one'"]
        assert "'t-not-console'" not in shell(api).history()


@async_test
async def test_history_is_kept_across_restarts_in_a_file_only_the_user_can_read(state: Path) -> None:
    async with core(editing) as (api, _):
        await shell(api).evaluate("'t-remembered'", console=True)
    path = state / "kelpye" / "python-history"
    assert path.is_file()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    async with core(editing) as (api, _):
        assert "'t-remembered'" in shell(api).history()


@async_test
async def test_history_keeps_at_most_limit_entries() -> None:
    async with core(editing) as (api, _):
        for n in range(3):
            await shell(api).evaluate(f"'t-{n}'", console=True)
        assert list(shell(api).history(limit=2)) == ["'t-2'", "'t-1'"]


# --- INTERRUPT_SIGNAL -----------------------------------------------------------------------


def handled() -> None:
    """The core installed a handler, so sending the signal can't kill the
    test process."""
    assert signal.getsignal(INTERRUPT_SIGNAL) not in (signal.SIG_DFL, signal.SIG_IGN, None)


@async_test
async def test_the_interrupt_signal_is_handled_from_startup_and_does_nothing_when_idle() -> None:
    async with core(editing) as (api, _):
        handled()
        os.kill(os.getpid(), INTERRUPT_SIGNAL)
        await asyncio.sleep(0.05)
        assert (await shell(api).evaluate("1")).status == "ok"


@async_test
async def test_the_interrupt_signal_interrupts_a_busy_evaluation() -> None:
    code = "import time\nt0 = time.monotonic()\nwhile time.monotonic() - t0 < 5:\n    pass\n"
    async with core(editing) as (api, _):
        handled()
        await shell(api).evaluate("1")  # the Shell exists before the loop is held
        timer = threading.Timer(0.3, os.kill, (os.getpid(), INTERRUPT_SIGNAL))
        timer.start()
        try:
            ev = await shell(api).evaluate(code)
        finally:
            timer.cancel()
        assert ev.status == "interrupted"
        assert (await shell(api).evaluate("1")).status == "ok"


@async_test
async def test_the_interrupt_signal_ends_an_awaiting_evaluation_interrupted() -> None:
    code = "import asyncio\nawait asyncio.sleep(30)"
    async with core(editing) as (api, _):
        handled()
        task = asyncio.create_task(shell(api).evaluate(code))
        await running(api, code)
        os.kill(os.getpid(), INTERRUPT_SIGNAL)
        assert (await asyncio.wait_for(task, 5)).status == "interrupted"

