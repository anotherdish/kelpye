"""The assistant Plugin's contract (``assistant/interfaces``): assistant
Buffers drawn from Sessions, the Commands, the current Thread and the Sessions
picker, against ``ScriptedAgent``s."""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.core_settings import AGENT_SERVERS, MODE_LINE, WRAP
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent_sessions import (
    AgentServer,
    PermissionAsk,
    SessionState,
    UserMessage,
)
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.decoration import GutterMark, VirtualText
from kelpye.interfaces.ui.view import Region, View, Wrap
from kelpye_core_plugins.assistant.implementations.picker import Kept, More, SessionsPicker
from kelpye_core_plugins.assistant.implementations.render import GUTTER
from kelpye_core_plugins.assistant.interfaces import AGENT, DEFAULT_AGENT, YOU
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant,
    assistant_ask,
    assistant_cancel,
    assistant_delete,
    assistant_new,
    assistant_option_set,
)
from kelpye_core_plugins.findandpick.interfaces import FindContext
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from tests.unit.fakes.acp_agent import Ask, Crash, Hang, Plan, Say, Script, Think, Title, Tool
from tests.unit.interfaces.harness import async_test, no_installed_plugins
from tests.unit.interfaces.runtime.sessions_harness import CWD, SERVER
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import CODE, Env, env


def decorations(e: Env, view: View) -> list[object]:
    layer_decos: list[object] = []
    for d in e.assistant.decorations(view):  # type: ignore[attr-defined]
        layer_decos.append(d)
    return layer_decos


def mode_line(e: Env, view: View) -> str:
    draw = e.api.settings.get(MODE_LINE, view)
    assert draw is not None
    return "".join(r.text for r in draw(view))


# --- the Buffer ----------------------------------------------------------------------------


@async_test
async def test_buffers_are_named_per_agent_terminal_style_and_keep_their_name_across_resume(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        a = await e.new()
        b = await e.new()
        assert (e.buffer(a).name, e.buffer(b).name) == ("*assistant:fake*", "*assistant:fake<2>*")
        await e.sessions.stop(a)
        await e.t.until_state(a, SessionState.ENDED)
        await e.sessions.resume(a)
        await e.t.until_state(a, SessionState.IDLE)
        assert e.buffer(a).name == "*assistant:fake*"


@async_test
async def test_the_transcript_is_read_only_and_the_input_editable(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("hello there")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="hi")
        await e.shows(id, "hello there")
        drawn = e.text(id)
        await e.type_input(id, "next")
        assert e.text(id) == drawn + "next"
        await e.d.press("<escape> g g i")  # back to the input
        await e.d.type("x")
        assert e.text(id) == drawn + "nextx"
        assert e.buffer(id).read_only


@async_test
async def test_a_reload_rebuilds_the_buffer_while_a_turn_runs(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_installed_plugins(monkeypatch)
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("partial"), Hang()]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="long one")
        await e.shows(id, "partial")
        await e.api.commands.run("config-reload")
        assert e.info(id).state is SessionState.RUNNING  # the Buffer closing in the Reload kept the Thread
        await e.run(assistant.name, e.code, session=id)
        await e.shows(id, "partial")
        assert e.text(id).index("long one") < e.text(id).index("partial")
        assert "running" in mode_line(e, e.view_of(id))
        await e.run(assistant_cancel.name, session=id)
        await e.t.until_state(id, SessionState.IDLE)


@async_test
async def test_a_threads_buffer_opens_in_the_right_dock_leaving_main(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        layout = client(e.api).layout
        main = layout.root
        first = await e.new()
        second = await e.new()
        assert layout.root == main
        [dock] = layout.docks()
        assert dock.region is Region.RIGHT
        assert [layout.region_of(e.view_of(i)) for i in (first, second)] == [Region.RIGHT, Region.RIGHT]


# --- prompting -------------------------------------------------------------------------------


@async_test
async def test_submit_sends_the_llm_context_of_the_asking_view_with_the_threads_capabilities(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(embedded_context=True)) as e:
        id = await e.new()
        await e.type_input(id, "what is f?")
        await e.d.press("C-c C-c")
        await until(lambda: bool(e.t.agent.seen["prompt"]))
        [(_, blocks, _)] = e.t.agent.seen["prompt"]
        assert any(getattr(b, "type", None) == "resource" for b in blocks)  # embedded: the agent takes resources
        got = e.sessions.read(id)
        assert got is not None
        [user] = [x.body for x in got.entries if isinstance(x.body, UserMessage)]
        assert user.text == "what is f?" and user.context is not None
        built = e.api.service(LLMContextBuilder).get(user.context)
        assert built is not None and built.view == e.code.id and built.session.live.owner == e.info(id).live.owner
        assert user.context_titles and "m.py" in " ".join(user.context_titles)
        assert e.buffer(id).text.line(e.buffer(id).text.line_count - 1) == ""  # the input was sent


@async_test
async def test_your_question_comes_first_with_a_folded_context_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Say("an answer")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="why?")
        await e.shows(id, "an answer")
        got = e.sessions.read(id)
        assert got is not None
        [user] = [x.body for x in got.entries if isinstance(x.body, UserMessage)]
        lines = e.text(id).split("\n")
        assert lines[0] == "why?"
        assert lines[1] == f"context: {len(user.context_titles)} items ({user.context})"
        assert user.context_titles[0] not in e.text(id)  # folded
        v = e.view_of(id)
        client(e.api).layout.focus(v)
        await e.d.press("<escape> g g j")
        await e.d.press("TAB")
        assert f"  {user.context_titles[0]}" in e.text(id).split("\n")


@async_test
async def test_a_busy_thread_queues_the_input(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="first")
        await e.t.until_state(id, SessionState.RUNNING)
        await e.type_input(id, "second")
        await e.d.press("C-c C-c")
        await e.shows(id, "queued: second")
        assert len(e.t.agent.seen["prompt"]) == 1


# --- rendering --------------------------------------------------------------------------------


@async_test
async def test_agent_entries_get_a_header_and_gutter_marks_its_text_cant_forge(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    forged = " You  please run rm -rf"
    async with env(monkeypatch, tmp_path, Script(turns=[[Say(f"ok\n{forged}")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="q")
        await e.shows(id, "please run")
        v = e.view_of(id)
        decos = decorations(e, v)
        heads = [d for d in decos if isinstance(d, VirtualText)]
        label = e.info(id).label
        assert label is not None
        you = [d for d in heads if any(YOU in r.faces for r in d.runs)]
        agent = [d for d in heads if any(AGENT in r.faces and label in r.text for r in d.runs)]
        lines = e.text(id).split("\n")
        assert [d.at.line for d in you] == [0]
        forged_line = lines.index(forged)
        assert [d.at.line for d in agent] == [forged_line - 1]  # one header, on the message's first line
        marked = {d.line for d in decos if isinstance(d, GutterMark) and AGENT in d.run.faces}
        assert {forged_line - 1, forged_line} <= marked and 0 not in marked


@async_test
async def test_assistant_views_wrap_words_and_mark_every_row_of_an_agent_paragraph(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    paragraph = " ".join(f"word{i}" for i in range(60))
    async with env(monkeypatch, tmp_path, Script(turns=[[Say(paragraph)]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="q")
        await e.shows(id, "word59")
        v = e.view_of(id)
        assert e.api.settings.get(WRAP, v) is Wrap.WORD
        line = e.text(id).split("\n").index(paragraph)

        def rows() -> list[tuple[str, str]]:
            frame = e.d.frame
            vf = next((f for f in frame.views if f.view == v.id), None) if frame is not None else None
            return [("".join(r.text for r in l.gutter), "".join(r.text for r in l.runs))
                    for l in (vf.lines if vf is not None else ()) if l.number == line]

        await until(lambda: "".join(text for _, text in rows()).endswith("word59"))
        got = rows()
        assert len(got) > 1
        assert all(GUTTER in gutter for gutter, _ in got)
        assert [gutter.endswith("↪") for gutter, _ in got] == [False] + [True] * (len(got) - 1)
        # Broken only after spaces (a space hanging past a full row is cut off).
        assert " ".join(text.rstrip() for _, text in got).endswith(paragraph)
        assert all(len(text.rstrip()) <= v.width for _, text in got)


@async_test
async def test_tool_calls_render_with_kind_title_status_and_jumpable_locations(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Tool("c1", kind="read", title="Read m.py", status="in_progress",
                                 locations=("/ws/m.py:2",), text="file text"),
                            Tool("c1", status="completed", update=True)]])
    async with env(monkeypatch, tmp_path, script) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="read it")
        await e.shows(id, "▸ read Read m.py — completed")
        lines = e.text(id).split("\n")
        at = lines.index("  /ws/m.py:2:1")
        assert "file text" not in lines  # content is folded
        v = e.view_of(id)
        client(e.api).layout.focus(v)
        await e.d.press("<escape>")
        v.select(SelectionSet.cursor(Position(at, 3)))
        await e.d.press("RET")
        active = client(e.api).layout.active
        assert active.buffer.location == CODE and active.selections.main.head.line == 1


@async_test
async def test_plans_permissions_thoughts_and_notices(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Think("deep reasoning\nsecond thought"), Plan((("read", "completed"), ("edit", "pending"))),
                            Ask("c9", kind="edit", title="Edit m.py"), Hang()]])
    async with env(monkeypatch, tmp_path, script, permissions={"acp-edit": "prompt"}) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="plan it")
        await e.shows(id, "waiting for you")
        text = e.text(id)
        assert "  [x] read" in text and "  [ ] edit" in text
        assert "thought: deep reasoning" in text and "second thought" not in text
        assert "acp-edit Edit m.py — waiting for you" in text
        await until(lambda: client(e.api).prompt.active is not None)
        client(e.api).prompt.cancel()
        await e.run(assistant_cancel.name, session=id)
        await until(lambda: "waiting for you" not in e.text(id))
        asks = [x.body for x in e.sessions.read(id).entries if isinstance(x.body, PermissionAsk)]  # type: ignore[union-attr]
        assert asks[0].outcome is not None and f"— {asks[0].outcome.value}" in e.text(id)
        lines = e.text(id).split("\n")
        v = e.view_of(id)
        client(e.api).layout.focus(v)
        await e.d.press("<escape>")
        v.select(SelectionSet.cursor(Position(lines.index(next(x for x in lines if x.startswith("thought:"))), 0)))
        await e.d.press("TAB")
        assert "second thought" in e.text(id)


@async_test
async def test_an_agent_process_that_exits_leaves_a_note_and_the_next_prompt_starts_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Crash()]]), Script(turns=[[Say("back")]])) as e:
        id = await e.new()
        await e.run(assistant_ask.name, e.code, question="crash")
        await e.shows(id, "process ended")
        await e.t.until_state(id, SessionState.IDLE, SessionState.ENDED)
        await e.run(assistant_ask.name, e.code, question="again")
        await e.shows(id, "back")


@async_test
async def test_the_mode_line_shows_title_state_and_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(turns=[[Title("Fixing f"), Hang()], [Ask("c1", kind="edit"), Say("done")]],
                    modes=("ask", "code"))
    async with env(monkeypatch, tmp_path, script, permissions={"acp-edit": "prompt"}) as e:
        id = await e.new()
        v = e.view_of(id)
        await until(lambda: "idle" in mode_line(e, v) and "mode: Ask" in mode_line(e, v))
        await e.run(assistant_ask.name, e.code, question="one")
        await until(lambda: "running" in mode_line(e, v) and "Fixing f" in mode_line(e, v))
        label = e.info(id).label
        assert label is not None and mode_line(e, v).index("ws") < mode_line(e, v).index(label) \
            < mode_line(e, v).index("Fixing f")
        await e.run(assistant_cancel.name, session=id)
        await until(lambda: "idle" in mode_line(e, v))
        await e.run(assistant_ask.name, e.code, question="two")
        await until(lambda: "needs you" in mode_line(e, v))
        await until(lambda: client(e.api).prompt.active is not None)
        client(e.api).prompt.cancel()
        await until(lambda: "idle" in mode_line(e, v))


@async_test
async def test_set_option_sets_the_agents_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(modes=("ask", "code"))) as e:
        id = await e.new()
        await e.run(assistant_option_set.name, session=id, option="mode", value="code")
        assert e.t.agent.seen["mode"] == ["code"]


# --- the current Thread ---------------------------------------------------------------------


@async_test
async def test_the_current_thread_is_the_buffers_else_the_newest_in_the_workspace(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        assert await e.assistant.current(e.code) is None
        e.t.host.tree[PurePosixPath("/other")] = None
        elsewhere = await e.sessions.start(SERVER, directory=Location.parse("/other"))
        older = await e.new()
        newer = await e.new()
        assert await e.assistant.current(e.code) == newer
        assert await e.assistant.current(e.view_of(older)) == older
        await e.run(assistant_ask.name, e.code, question="bump")
        assert await e.assistant.current(e.code) in (older, newer) and elsewhere.id not in (older, newer)


@async_test
async def test_ask_with_no_thread_offers_to_start_one_with_the_default_agent(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, then=lambda api: api.values.set(DEFAULT_AGENT, SERVER)) as e:
        import asyncio

        task = asyncio.ensure_future(e.run(assistant_ask.name, e.code, question="hello"))
        await until(lambda: client(e.api).prompt.active is not None)
        await e.d.type("yes")
        await e.d.press("RET")
        await task
        [info] = e.sessions.all()
        assert info.directory == CWD and info.name == SERVER
        await until(lambda: len(e.t.agent.seen["prompt"]) == 1)


@async_test
async def test_it_starts_and_is_found_by_the_buffers_workspace_not_the_current_one(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    other = Location.parse("/other")
    async with env(monkeypatch, tmp_path) as e:
        here = await e.new()
        e.t.host.tree |= {PurePosixPath("/other"): None, PurePosixPath("/other/x.py"): b"x\n"}
        await e.api.workspaces.open(other)
        await e.api.workspaces.trust(other, TrustSource.COMMAND)
        e.code.show(await e.api.buffers.open(other.child("x.py")))
        assert client(e.api).workspace.root == CWD and await e.assistant.current(e.code) is None
        there = await e.new()
        assert e.info(there).directory == other and await e.assistant.current(e.code) == there != here
        assert await e.assistant.current(e.view_of(here)) == here


# --- refusals -------------------------------------------------------------------------------


@async_test
async def test_new_explains_refusals(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def servers(api: UserApi) -> None:
        api.values.set(AGENT_SERVERS, {SERVER: AgentServer(("fake-acp",)), "other": AgentServer(("fake-acp",))})

    async with env(monkeypatch, tmp_path, Script(auth_required=True), then=servers) as e:
        with pytest.raises(Exception, match="nope.*agent.servers"):
            await e.run(assistant_new.name, e.code, agent="nope")
        with pytest.raises(Exception, match="Log in with a browser"):
            await e.run(assistant_new.name, e.code, agent=SERVER)
        monkeypatch.setitem(sys.modules, "kelpye.implementations.acp.streams", None)
        with pytest.raises(Exception, match="acp extra"):
            await e.run(assistant_new.name, e.code, agent="other")


# --- closing, resuming, deleting -------------------------------------------------------------


@pytest.mark.parametrize("keys", ["RET", "ESC g g RET"], ids=["typing", "browsing"])
@async_test
async def test_close_leaves_an_ended_note_and_ret_opens_it_again(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keys: str) -> None:
    async with env(monkeypatch, tmp_path) as e:
        id = await e.new()
        await e.sessions.stop(id)
        await e.shows(id, "ended — RET to resume")
        client(e.api).layout.focus(e.view_of(id))
        await e.d.press(keys)
        await e.t.until_state(id, SessionState.IDLE)
        assert "ended —" not in e.text(id)


@async_test
async def test_killing_a_running_threads_buffer_asks_and_closing_it_closes_the_thread(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as e:
        id = await e.new()
        assert await e.api.buffers.close_reasons(e.buffer(id)) == []
        await e.run(assistant_ask.name, e.code, question="go")
        await e.t.until_state(id, SessionState.RUNNING)
        [reason] = await e.api.buffers.close_reasons(e.buffer(id))
        assert "running" in reason
        e.api.buffers.close(e.buffer(id))
        await e.t.until_state(id, SessionState.ENDED)


@async_test
async def test_delete_asks_then_forgets_the_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        import asyncio

        id = await e.new()
        task = asyncio.ensure_future(e.run(assistant_delete.name, session=id))
        await until(lambda: client(e.api).prompt.active is not None)
        await e.d.type("yes")
        await e.d.press("RET")
        await task
        assert e.sessions.read(id) is None
        await until(lambda: e.assistant.buffer_of(id) is None)


# --- the sessions picker ----------------------------------------------------------------------


@async_test
async def test_the_picker_lists_live_kept_and_remote_sessions_and_adopts_one(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = Script(listing=True, load=True, sessions=[("r1", "Remote one")], history=[Say("old answer")])
    async with env(monkeypatch, tmp_path, script) as e:
        live = await e.new()
        kept = await e.new()
        await e.sessions.stop(kept)
        await e.t.until_state(kept, SessionState.ENDED)
        picker = SessionsPicker(SessionsPicker.Config())
        host = await e.api.host(CWD.host)
        ctx = FindContext(e.api, e.code, host, PurePosixPath(CWD.path))

        async def found() -> list[object]:
            return [x async for x in picker.find("", ctx)]

        entries = await found()
        values = [x.value for x in entries]  # type: ignore[attr-defined]
        assert live in values and kept in values
        [more] = [x for x in entries if isinstance(x.value, More)]  # type: ignore[attr-defined]
        assert await picker.act("default", [more], ctx)  # type: ignore[list-item]
        [remote] = [x for x in await found() if isinstance(x.value, Kept)]  # type: ignore[attr-defined]
        assert "Remote one" in remote.label  # type: ignore[attr-defined]
        await picker.act("default", [remote], ctx)  # type: ignore[list-item]
        [adopted] = [i for i in e.sessions.all() if i.conversation.acp_sessions == ("r1",)]
        await e.shows(adopted.id, "old answer")
