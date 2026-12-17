"""The bundled ``repl`` Plugin (kelpye_core_plugins/repl/interfaces): the Console,
the eval Commands and the ``python`` Agent Tools, all frontends on the
core's Python Shell (runtime/python.py). Tests enable it alongside the
harness's ``editing`` stand-in, so printable keys insert and a prompt's RET
accepts; the bindings test runs the starter instead.
"""

from __future__ import annotations

from kelpye_core_plugins import starter

import asyncio
import dataclasses
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye_core_plugins.repl.interfaces import (
    CONSOLE,
    CONSOLE_KEYS,
    EVAL_BUFFER,
    EVAL_EXPRESSION,
    EVAL_LINE,
    EVAL_REGION,
    IPYTHON,
    OPEN_CONSOLE,
    PLUGIN,
    REPL,
)
from kelpye.interfaces.runtime.agent import AgentTool
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.runtime.python import EvaluationFinished, EvaluationStarted
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import AgentChannel, ImageContent, TextContent, ToolResult
from kelpye.interfaces.ui.embed import EmbedInstance, EmbedKind
from kelpye.interfaces.ui.keymap import Bound, Key, KeyBind, format_keys, key_prefix, parse_keys
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    agent,
    deny,
    async_test,
    core,
    editing,
    isolate_state,
    logged,
    no_installed_plugins,
    prompted,
    session_owner,
    view,
)
from tests.unit.interfaces.ui.test_read_embed import PNG
from tests.unit.interfaces.ui.ui_helpers import client, until
from kelpye_core_plugins.evil.interfaces import NORMAL

EMBEDS = dataclasses.replace(HELLO, embeds=frozenset(EmbedKind) - {EmbedKind.TERMINAL})  # the core draws Terminals

RICH = f"""
class TRich:
    def __init__(self, kind):
        self.kind = kind
    def __repr__(self):
        return 't-rich-alt'
    def _repr_png_(self):
        return {PNG!r} if self.kind == 'png' else None
    def _repr_html_(self):
        return '<script>1</script><b>t-html</b>' if self.kind == 'html' else None
"""


@pytest.fixture(autouse=True)
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return isolate_state(monkeypatch, tmp_path)


@pytest.fixture
def repl() -> type[Plugin]:
    """The bundled Plugin class, as ``init.py`` imports it."""
    from kelpye_core_plugins import ReplPlugin  # type: ignore[attr-defined]

    return ReplPlugin  # type: ignore[no-any-return]


def with_repl(cls: type[Plugin], *, grant: bool = False, **config: Any) -> Callable[[UserApi], None]:
    """``editing`` and ``cls``; with ``grant``, ``agent.permissions`` allows the python tools."""
    def init(api: UserApi) -> None:
        editing(api)
        api.enable(cls, **config)
        if grant:
            api.values.update(AGENT_PERMISSIONS, {"agent-python-*": "allow"})

    return init


def console_buffer(api: PluginApi) -> Buffer:
    layout = client(api).layout
    shown = [v.buffer for v in (*layout.views(), *layout.floats())]
    found = [b for b in (*shown, *api.buffers.all()) if b.name == CONSOLE]
    assert found, "no Console"
    return found[0]


async def open_console(api: PluginApi) -> View:
    await api.commands.run(OPEN_CONSOLE)
    v = client(api).view
    assert v.buffer.name == CONSOLE
    return v


def transcript(api: PluginApi) -> str:
    return str(console_buffer(api).text)


async def shows(api: PluginApi, pattern: str) -> None:
    """Wait until the Console's text matches ``pattern`` (a regex)."""
    await until(lambda: re.search(pattern, transcript(api), re.S) is not None)


def finished(api: PluginApi) -> list[EvaluationFinished]:
    return [r.event for r in logged(api, EvaluationFinished)]


async def submit(api: PluginApi, d: Driver, code: str) -> None:
    """Type ``code`` into the input region and press RET."""
    await d.type(code)
    await d.press("RET")


async def attached(api: UserApi, d: Driver | None) -> AgentChannel:
    assert d is not None
    return await agent(api, d)


def payload(result: ToolResult) -> Any:
    assert not result.is_error, result
    first = result.content[0]
    assert isinstance(first, TextContent)
    return json.loads(first.text)


# --- bindings ---------------------------------------------------------------------------------


@async_test
async def test_the_starter_binds_its_leader_keys_under_spc(repl: type[Plugin]) -> None:
    async with core(starter.activate) as (api, _):
        v = view(api)
        for e in key_prefix("SPC", repl.leader_keybinds):
            if isinstance(e, KeyBind):
                got = api.keys.resolve(e.keys, v, NORMAL)
                assert isinstance(got, Bound) and got.command == e.command, e


@async_test
async def test_the_console_is_a_plain_ipython_repl_with_evil_enabled(repl: type[Plugin]) -> None:
    async with core(starter.activate) as (api, d):
        assert d is not None
        v = await open_console(api)
        assert v.buffer.type == REPL and v.key_state == IPYTHON
        await d.type("jk = 1")  # evil's escape keys and normal state don't apply
        assert v.key_state == IPYTHON
        assert str(v.buffer.text).endswith("jk = 1")
        await d.press("DEL")
        assert str(v.buffer.text).endswith("jk = ")
        execute = api.keys.resolve(parse_keys("M-x"), v, v.key_state)  # stateless GLOBAL keys still reach it
        assert isinstance(execute, Bound) and execute.command == "execute-command"


@async_test
async def test_the_console_binds_console_keys(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = await open_console(api)
        for keys, target in CONSOLE_KEYS.items():
            command, args = (target, {}) if isinstance(target, str) else target
            got = api.keys.resolve(parse_keys(keys), v, v.key_state)
            assert isinstance(got, Bound) and (got.command, dict(got.args)) == (command, args), keys


@async_test
async def test_repl_binds_no_keys_outside_the_console(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = view(api)
        leader = {format_keys(e.keys): e.command for e in key_prefix("SPC", repl.leader_keybinds)
                  if isinstance(e, KeyBind)}
        commands = {t if isinstance(t, str) else t[0] for t in CONSOLE_KEYS.values()} | set(leader.values())
        ours = {c for c in commands if c.startswith(("console-", "eval-", "open-python"))}  # not editing's
        for keys in (*CONSOLE_KEYS, *leader):
            got = api.keys.resolve(parse_keys(keys), v, v.key_state)
            assert not (isinstance(got, Bound) and got.command in ours), keys


# --- the Console ------------------------------------------------------------------------------


@async_test
async def test_open_console_shows_the_console_buffer_owned_by_repl(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = await open_console(api)
        assert v.buffer.owner == PLUGIN


@async_test
async def test_ret_runs_complete_code_and_shows_in_and_out(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "1 + 1")
        await shows(api, r"In \[1\]:.*1 \+ 1.*Out\[1\]:\s*2")


@async_test
async def test_ret_on_incomplete_code_inserts_a_newline_and_the_indent(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "def f():")
        assert "def f():\n    " in transcript(api)
        assert logged(api, EvaluationStarted) == []


@async_test
async def test_ret_on_invalid_code_runs_it_to_show_the_error(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "1 +* 2")
        await shows(api, r"In \[1\]:.*SyntaxError")


@async_test
async def test_console_evaluations_run_as_the_console(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "1")
        await until(lambda: bool(finished(api)))
        [started] = logged(api, EvaluationStarted)
        assert started.source not in ("user", PLUGIN)


@pytest.mark.security
@async_test
async def test_the_transcript_cant_be_edited_outside_the_input_region(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        v = await open_console(api)
        await submit(api, d, "1 + 1")
        await shows(api, r"Out\[1\]")
        first_line = transcript(api).split("\n")[0]
        v.select(SelectionSet.cursor(Position(0, 0)))
        await d.type("z")
        assert transcript(api).split("\n")[0] == first_line


@async_test
async def test_a_queued_evaluation_shows_queued_until_it_runs(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        await open_console(api)
        slow = asyncio.create_task(api.python.evaluate("import asyncio\nawait asyncio.sleep(0.2)", console=True))
        queued = asyncio.create_task(api.python.evaluate("'t-later'", console=True))
        await shows(api, r"t-later.*\(queued\)|\(queued\).*t-later")
        await slow
        await queued
        await until(lambda: "(queued)" not in transcript(api))


@async_test
async def test_a_plugins_evaluation_appears_in_the_console_with_its_output(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        await open_console(api)
        await api.python.evaluate("print('t-printed')\n6 * 7")
        await shows(api, r"t-printed.*Out\[\d+\]:\s*42")


@async_test
async def test_an_agents_evaluation_shows_its_owner_label(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        await open_console(api)
        payload(await channel.call("agent-python-eval", {"code": "'t-from-agent'"}))
        await shows(api, rf"In \[\d+\][^\n]*{re.escape(channel.label)}[^\n]*\n?.*t-from-agent")


@async_test
async def test_a_python_permission_change_appears_as_a_note(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        channel = await attached(api, d)
        await open_console(api)
        api.grant(await session_owner(api, channel), "agent-python-eval")
        label = re.escape(channel.label)
        await shows(api, rf"{label}[^\n]*agent-python-eval")


@async_test
async def test_c_c_c_c_cancels_the_running_evaluation(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "import asyncio")
        await until(lambda: len(finished(api)) == 1)
        await d.type("await asyncio.sleep(30)")
        for chord in parse_keys("RET"):
            await d.session.send(Key(chord, None))
        await until(lambda: len(logged(api, EvaluationStarted)) == 2)
        await d.press("C-c C-c")
        await until(lambda: [f.status for f in finished(api)] == ["ok", "cancelled"])


@async_test
async def test_m_p_and_m_n_walk_the_history(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "1 + 1")
        await submit(api, d, "2 + 2")
        await until(lambda: len(finished(api)) == 2)
        await d.press("M-p")
        assert transcript(api).rstrip("\n").endswith("2 + 2")
        await d.press("M-p")
        assert transcript(api).rstrip("\n").endswith("1 + 1")
        await d.press("M-n")
        assert transcript(api).rstrip("\n").endswith("2 + 2")


@async_test
async def test_tab_completes_from_the_live_namespace(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await api.python.evaluate("t_zebra_value = 1")
        await d.type("t_zeb")
        await d.press("TAB")
        active = client(api).prompt.active
        assert active is not None
        assert "t_zebra_value" in [c.label for c in active.candidates]
        await d.press("RET")
        assert transcript(api).rstrip("\n").endswith("t_zebra_value")


@async_test
async def test_the_console_is_rebuilt_after_a_reload_with_its_transcript(
    repl: type[Plugin], monkeypatch: pytest.MonkeyPatch
) -> None:
    no_installed_plugins(monkeypatch)
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        await open_console(api)
        await submit(api, d, "'t-before-reload'")
        await shows(api, r"Out\[1\]:\s*'t-before-reload'")
        await api.commands.run("reload-config")
        await open_console(api)
        await shows(api, r"In \[1\]:.*'t-before-reload'.*Out\[1\]:\s*'t-before-reload'")


# --- rich outputs -----------------------------------------------------------------------------


async def embedded(api: PluginApi, d: Driver, v: View) -> list[EmbedInstance]:
    """The Embed instances drawn in ``v``, once there are any."""

    def found() -> bool:
        vf = d.view_frame(v.id)
        return vf is not None and bool(vf.embeds)

    for _ in range(500):
        await d.press("C-g")  # any input, so a new Frame arrives
        if found():
            break
        await asyncio.sleep(0.01)
    vf = d.view_frame(v.id)
    assert vf is not None and vf.embeds, "nothing embedded in the Console"
    return [EmbedInstance(p.embed, v.id) for p in vf.embeds]


@async_test
async def test_an_image_result_is_an_image_embed_with_text_plain_as_alt(repl: type[Plugin]) -> None:
    async with core(with_repl(repl), hello=EMBEDS) as (api, d):
        assert d is not None
        v = await open_console(api)
        await api.python.evaluate(RICH + "TRich('png')", console=True)
        [instance] = await embedded(api, d, v)
        snap = await api.read_embed(instance)
        assert snap.kind == EmbedKind.IMAGE and snap.alt == "t-rich-alt"
        assert snap.image is not None and snap.image.data == PNG


@pytest.mark.security
@async_test
async def test_an_html_result_is_a_scripted_page_with_text_plain_as_alt(repl: type[Plugin]) -> None:
    async with core(with_repl(repl), hello=EMBEDS) as (api, d):
        assert d is not None
        v = await open_console(api)
        await api.python.evaluate(RICH + "TRich('html')", console=True)
        [instance] = await embedded(api, d, v)
        snap = await api.read_embed(instance)
        assert snap.kind == EmbedKind.PAGE and snap.alt == "t-rich-alt"
        assert snap.page is not None and snap.page.scripts
        entry = snap.page.files[snap.page.entry].data
        assert b"t-html" in entry


@async_test
async def test_a_plain_result_is_drawn_as_text(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        await open_console(api)
        await api.python.evaluate(RICH + "TRich('none')", console=True)
        await shows(api, r"Out\[\d+\]:\s*t-rich-alt")


# --- eval Commands ----------------------------------------------------------------------------


@async_test
async def test_eval_expression_shows_the_result_in_the_echo_area(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        task = asyncio.create_task(api.commands.run(EVAL_EXPRESSION))
        await until(lambda: task.done() or client(api).prompt.active is not None)
        await d.type("6*7")
        await d.press("RET")
        await asyncio.wait_for(task, 5)
        await until(lambda: "42" in d.echo())


@async_test
async def test_eval_expression_shows_an_error_in_the_echo_area(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        task = asyncio.create_task(api.commands.run(EVAL_EXPRESSION))
        await until(lambda: task.done() or client(api).prompt.active is not None)
        await d.type("1/0")
        await d.press("RET")
        await asyncio.wait_for(task, 5)
        await until(lambda: "ZeroDivisionError" in d.echo())


@async_test
async def test_eval_buffer_runs_the_buffer_and_appears_in_the_console(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        view(api).show(api.buffers.create("t-code", text="print('t-from-buffer')\n"))
        await api.commands.run(EVAL_BUFFER)
        await open_console(api)
        await shows(api, r"print\('t-from-buffer'\).*\nt-from-buffer")


@async_test
async def test_eval_line_runs_the_cursors_line(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = view(api)
        v.show(api.buffers.create("t-code", text="print('t-line-one')\nprint('t-line-two')\n"))
        v.select(SelectionSet.cursor(Position(1, 0)))
        await api.commands.run(EVAL_LINE)
        await open_console(api)
        await shows(api, r"\nt-line-two")
        assert "\nt-line-one" not in transcript(api)


@async_test
async def test_eval_region_runs_the_selected_text(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = view(api)
        v.show(api.buffers.create("t-code", text="print('t-reg-a')\nprint('t-reg-b')\n"))
        v.select(SelectionSet((Selection(Position(1, 0), Position(1, 16)),)))
        await api.commands.run(EVAL_REGION)
        await open_console(api)
        await shows(api, r"\nt-reg-b")
        assert "\nt-reg-a" not in transcript(api)


@async_test
async def test_eval_commands_evaluate_as_the_console_with_the_view(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        v = view(api)
        v.show(api.buffers.create("t-code", text="buffer().name\n"))
        await api.commands.run(EVAL_BUFFER)
        await until(lambda: bool(finished(api)))
        [started] = logged(api, EvaluationStarted)
        assert started.event.scope == v.scope and started.source not in ("user", PLUGIN)
        await open_console(api)
        await shows(api, r"Out\[1\]:\s*'t-code'")


# --- the python Agent Tools -------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_the_python_tools_are_their_own_permissions_and_prompt_by_default(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, _):
        names = {cls.name for cls in api.extension_types(AgentTool)}
        assert {"agent-python-eval", "agent-python-complete"} <= names
        assert api.agent_permissions.decide("agent-python-eval").policy == "prompt"
        assert api.agent_permissions.decide("agent-python-complete").policy == "prompt"


@pytest.mark.security
@async_test
async def test_python_eval_denied_by_the_user_doesnt_run(repl: type[Plugin]) -> None:
    async with core(with_repl(repl)) as (api, d):
        assert d is not None
        channel = await attached(api, d)
        call = asyncio.create_task(channel.call("agent-python-eval", {"code": "t_ran = 1"}))
        await prompted(api)
        await deny(d)
        result = await call
        assert result.is_error
        assert logged(api, EvaluationStarted) == []


@async_test
async def test_python_eval_returns_status_output_and_the_result_text(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        code = "import sys\nprint('t-out')\nprint('t-err', file=sys.stderr)\n't-' + 'value'"
        got = payload(await channel.call("agent-python-eval", {"code": code}))
        assert set(got) == {"number", "status", "output", "result", "error", "cut", "result_cut"}
        assert (got["status"], got["result"], got["error"], got["cut"], got["result_cut"]) == (
            "ok", "'t-value'", None, 0, 0)
        assert got["output"].index("t-out") < got["output"].index("t-err")


@async_test
async def test_python_eval_returns_a_failure_as_ename_evalue_and_traceback(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-python-eval", {"code": "def t_boom():\n    1 / 0\nt_boom()"}))
        assert (got["status"], got["result"]) == ("error", None)
        error = got["error"]
        assert (error["ename"], error["evalue"]) == ("ZeroDivisionError", "division by zero")
        assert any("t_boom" in line for line in error["traceback"])
        assert not any("\x1b" in line for line in error["traceback"])


@async_test
async def test_python_eval_returns_displayed_and_result_images_as_image_content(repl: type[Plugin]) -> None:
    code = RICH + "from IPython.display import display\ndisplay(TRich('png'))\nTRich('png')"
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        result = await channel.call("agent-python-eval", {"code": code})
        images = [c for c in result.content if isinstance(c, ImageContent)]
        assert [(i.media_type, i.data) for i in images] == [("image/png", PNG), ("image/png", PNG)]


@async_test
async def test_python_eval_cuts_text_past_max_output_keeping_the_end(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True, max_output=100)) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-python-eval", {"code": "print('T-HEAD' + 'x' * 300 + 'T-TAIL')"}))
        assert len(got["output"]) == 100 and got["output"].rstrip().endswith("T-TAIL")
        assert got["cut"] == len("T-HEAD" + "x" * 300 + "T-TAIL\n") - 100


@async_test
async def test_python_eval_cuts_a_result_past_max_output_keeping_the_start(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True, max_output=100)) as (api, d):
        channel = await attached(api, d)
        got = payload(await channel.call("agent-python-eval", {"code": "'T-HEAD' + 'x' * 300 + 'T-TAIL'"}))
        assert got["status"] == "ok" and got["result"].startswith("'T-HEAD") and len(got["result"]) == 100
        assert got["result_cut"] == len(repr("T-HEAD" + "x" * 300 + "T-TAIL")) - 100


@async_test
async def test_python_eval_runs_as_the_session(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        owner = await session_owner(api, channel)
        await channel.call("agent-python-eval", {"code": "1"})
        [started] = logged(api, EvaluationStarted)
        assert started.source == owner


@async_test
async def test_python_complete_returns_start_end_and_text_kind_pairs(repl: type[Plugin]) -> None:
    async with core(with_repl(repl, grant=True)) as (api, d):
        channel = await attached(api, d)
        payload(await channel.call("agent-python-eval", {"code": "def t_zebra_fn(): pass"}))
        got = payload(await channel.call("agent-python-complete", {"code": "x = t_zeb", "cursor": 9}))
        assert (got["start"], got["end"]) == (4, 9)
        assert ["t_zebra_fn", "function"] in got["matches"]
