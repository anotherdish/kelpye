"""Slash commands, queued messages, the context picker and the usage meter."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.core_settings import MODE_LINE
from kelpye.interfaces.runtime.agent_sessions import SessionId, SessionState, UserMessage
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.assistant.interfaces.commands import assistant_ask, assistant_context_pick
from kelpye_core_plugins.completion.interfaces import DELAY
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Why
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from tests.unit.fakes.acp_agent import Commands, Hang, Say, Script, Steered, Used
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env
from tests.unit.kelpye_core_plugins.assistant.interfaces.test_mentions import draft, rows

OFFERED = Commands((("compact", "Shorten the conversation", ""), ("review", "Review changes", "what to review")))


@asynccontextmanager
async def thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: Script) -> AsyncIterator[tuple[Env, SessionId]]:
    def setup(api: UserApi) -> None:
        api.values.set(DELAY, 0.0)

    async with env(monkeypatch, tmp_path, script, then=setup) as e:
        e.t.host.tree[PurePosixPath("/ws/a b.py")] = b"x\n"
        id = await e.new()
        client(e.api).layout.focus(e.view_of(id))
        if script.opening:
            await until(lambda: bool(e.info(id).conversation.commands))
            await until(lambda: bool(e.assistant.views[id].info.conversation.commands))  # type: ignore[attr-defined]
        yield e, id


def said(e: Env, id: SessionId) -> list[UserMessage]:
    got = e.sessions.read(id)
    assert got is not None
    return [x.body for x in got.entries if isinstance(x.body, UserMessage)]


async def prompts(e: Env, count: int) -> list[list[str]]:
    """The text blocks of each prompt the agent got, once it got ``count``."""
    await until(lambda: len(e.t.agent.seen["prompt"]) >= count)
    return [[b.text for b in blocks if b.type == "text"] for _, blocks, _ in e.t.agent.seen["prompt"]]


# --- commands -----------------------------------------------------------------------------


@async_test
async def test_slash_completes_the_agents_commands_which_go_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script(opening=[OFFERED])) as (e, id):
        await e.d.type("/")
        await until(lambda: set(rows(e)) == {"/compact", "/review", "/clear"})
        await e.d.type("com")
        await until(lambda: rows(e) == ["/compact"])
        await e.d.press("RET")
        assert draft(e, id) == "/compact"
        await e.d.press("RET")
        assert await prompts(e, 1) == [["/compact"]]
        assert len(e.t.agent.seen["prompt"][0][1]) == 1  # no links either
        assert said(e, id) == [UserMessage("/compact")]


@async_test
async def test_a_commands_mentions_reach_the_agent_as_absolute_paths(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script(opening=[OFFERED])) as (e, id):
        await e.run(assistant_ask.name, e.code, question='/review @m.py#L1-2 and @"a b.py"', session=id)
        assert await prompts(e, 1) == [['/review @/ws/m.py#L1-2 and @"/ws/a b.py"']]
        assert said(e, id)[0].text == '/review @m.py#L1-2 and @"a b.py"'


@pytest.mark.parametrize("text", ["/etc/hosts is wrong", "/unknown thing", "see /compact"])
@async_test
async def test_other_slashes_are_ordinary_messages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str) -> None:
    async with thread(monkeypatch, tmp_path, Script(opening=[OFFERED])) as (e, id):
        await e.run(assistant_ask.name, e.code, question=text, session=id)
        await prompts(e, 1)
        assert said(e, id)[0].context is not None


@async_test
async def test_clear_starts_a_new_thread_and_keeps_the_old(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """However fast it is typed: RET sends what is complete even while the popup is still open."""
    async with thread(monkeypatch, tmp_path, Script(opening=[OFFERED])) as (e, id):
        await e.d.type("/clear")
        await e.d.press("RET")
        await until(lambda: len(e.sessions.all()) == 2)
        [new] = [i.id for i in e.sessions.all() if i.id != id]
        await until(lambda: e.assistant.buffer_of(new) is client(e.api).layout.active.buffer)
        assert e.info(id).state is SessionState.IDLE and not said(e, id)


# --- the queue ----------------------------------------------------------------------------


@async_test
async def test_ret_queues_up_takes_back_and_a_stopped_turn_holds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script(turns=[[Hang()]])) as (e, id):
        for text in ("first", "second", "third"):
            await e.d.type(text)
            await e.d.press("RET")
        await e.shows(id, "queued: second\nqueued: third\n")
        await e.d.press("<up>")
        await until(lambda: draft(e, id) == "third")
        assert [q.text for q in e.info(id).conversation.queue] == ["second"]
        await e.d.press("C-u C-c C-k")
        await e.shows(id, "held")
        assert draft(e, id) == "" and len(said(e, id)) == 1
        await e.d.press("RET")
        await prompts(e, 2)
        assert [m.text for m in said(e, id)] == ["first", "second"]


@async_test
async def test_send_now_sends_the_draft_into_the_turn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script(steering=True, turns=[[Steered(), Say("done")]])) as (e, id):
        await e.d.type("first")
        await e.d.press("RET")
        await prompts(e, 1)
        await e.d.type("and @m.py")
        await e.d.press("M-RET")
        await e.shows(id, "done")
        [(_, blocks, _)] = e.t.agent.seen["steer"]
        assert blocks[-1]["text"] == "and @m.py"
        assert [m.text for m in said(e, id)] == ["first", "and @m.py"] and draft(e, id) == ""


# --- the context --------------------------------------------------------------------------


@async_test
async def test_an_item_removed_from_the_context_is_left_out_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script()) as (e, id):
        v = e.view_of(id)
        await e.d.press("ESC SPC a c")
        await until(lambda: (p := client(e.api).prompt.active) is not None
                    and any(c.label.startswith("[x] m.py") for c in p.candidates))
        await e.d.type("m.py")
        await e.d.press("RET")
        await until(lambda: (p := client(e.api).prompt.active) is not None
                    and any(c.label.startswith("[ ] m.py") for c in p.candidates))
        await e.d.press("C-g")
        assert "removed" in "".join(r.text for r in e.api.settings.get(MODE_LINE, v.buffer)(v))
        builder = e.api.service(LLMContextBuilder)
        assert not builder.recent()  # looking builds nothing
        for expected in (True, False):
            await e.type_input(id, "q")
            await e.d.press("RET")
            await until(lambda: e.info(id).state is SessionState.IDLE and not draft(e, id))
            c = builder.recent()[0]
            assert any(x.why is Why.REMOVED and x.inclusion is Inclusion.EXCLUDED for x in c.entries) is expected
            assert ("def f(x)" in str(c.parts)) is not expected


@async_test
async def test_a_stopped_sessions_context_can_be_previewed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script()) as (e, id):
        await e.sessions.stop(id)
        await until(lambda: e.assistant.views[id].info.state is SessionState.ENDED)  # type: ignore[attr-defined]
        assert await e.assistant.context(e.view_of(id))  # as a new Live, holding no grants, would get it
        assert assistant_context_pick.name in {c.name for c in e.api.commands.all()}


# --- the meter ----------------------------------------------------------------------------


@async_test
async def test_the_mode_line_says_how_full_the_context_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, Script(turns=[[Used(90_000, 200_000, 0.42)], [Used(180_000, 200_000)]])) as (e, id):
        v = e.view_of(id)
        for shown, faces in (("context 45% of 200k, $0.42", ()), ("context 90% of 200k", ("warning",))):
            await e.run(assistant_ask.name, e.code, question="q", session=id)
            await until(lambda: any(r.text == shown and tuple(r.faces) == faces  # noqa: B023
                                    for r in e.api.settings.get(MODE_LINE, v.buffer)(v)))
            await until(lambda: e.info(id).state is SessionState.IDLE)
