"""The link to an adapter inside a harness (``HARNESS_SYNC``): the state it
reports, and that a question arrives exactly one way."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from kelpye.implementations.core import harness_link
from kelpye.implementations.core.owners import acting
from kelpye.interfaces.commands import config_reload
from kelpye.interfaces.runtime.agent import AgentToolCalled, HarnessStateChanged
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, Delivery, HarnessState
from kelpye.interfaces.runtime.harness import HARNESS_SYNC
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import Audience
from kelpye.interfaces.ui.view import ViewId
from tests.unit.interfaces.harness import allow_agents, async_test, core, isolate_home, isolate_state, logged, tooled
from tests.unit.interfaces.runtime.harness_helpers import (
    Adapter,
    Linked,
    Mod,
    bind,
    fake,
    launched,
    noted,
    serving,
    token_of,
)
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture
def notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)
    monkeypatch.setattr(harness_link, "TAKE_SECONDS", 0.2)
    return tmp_path / "notes"


@dataclass
class Env:
    api: UserApi
    notes: Path
    session: AgentSessionInfo
    start: dict[str, Any]
    mod: Mod
    d: Any

    def ask(self, text: str) -> asyncio.Task[Delivery]:
        return asyncio.create_task(self.api.agent_sessions.ask(self.session.id, text))  # type: ignore[arg-type]

    def typed(self) -> str:
        return "".join(n["typed"] for n in noted(self.notes) if "typed" in n)

    def told(self) -> list[str]:
        return [n.text for n in self.api.notifications.history() if self.session.label in n.text]

    @property
    def state(self) -> HarnessState | None:
        info = self.api.agent_sessions.get(self.session.id)
        assert info is not None
        return info.state


@asynccontextmanager
async def linked(notes: Path) -> AsyncIterator[Env]:
    def setup(api: UserApi) -> None:
        tooled(api)
        allow_agents(api)

    async with core(setup) as (api, d):
        serving(api, notes.parent)
        made, start = await launched(api, notes, fake(notes, Linked))
        yield Env(api, notes, made.session, start, await Mod.of(api, start), d)


# --- delivery ---------------------------------------------------------------------------------------


@async_test
async def test_a_question_it_takes_is_queued_and_never_pasted(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?\x1b[31m")
        question = await waiting
        assert question["text"] == " why?[31m" and await asking is Delivery.QUEUED
        polling = asyncio.create_task(e.mod.sync(done={question["id"]: True}))
        await asyncio.sleep(0.3)
        assert not e.typed() and not e.told() and not polling.done()
        polling.cancel()


@async_test
async def test_one_it_never_takes_is_pasted_and_taking_it_later_gets_nothing(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.sync())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        offer = (await waiting)["offer"]
        assert await asking is Delivery.PASTED
        await until(lambda: "why?" in e.typed())
        late = asyncio.create_task(e.mod.sync(take=offer))
        await asyncio.sleep(0.05)
        assert not late.done()  # held, with nothing to give
        late.cancel()


@async_test
async def test_with_no_adapter_there_it_is_pasted_at_once(notes: Path) -> None:
    async with linked(notes) as e:
        assert await e.ask("why?") is Delivery.PASTED
        await until(lambda: "why?" in e.typed())


@async_test
async def test_one_the_harness_drops_is_pasted_and_the_user_told(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        question = await waiting
        assert await asking is Delivery.QUEUED
        polling = asyncio.create_task(e.mod.sync(done={question["id"]: False}))
        await until(lambda: "why?" in e.typed() and bool(e.told()))
        assert "wasn't sent" in e.told()[0]
        polling.cancel()


@async_test
async def test_one_whose_outcome_the_adapter_cant_tell_is_reported_not_pasted(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        question = await waiting
        assert await asking is Delivery.QUEUED
        polling = asyncio.create_task(e.mod.sync(done={question["id"]: None}))
        await until(lambda: bool(e.told()))
        assert "Can't tell" in e.told()[0] and "why?" in e.told()[0] and not e.typed()
        polling.cancel()


@pytest.mark.parametrize("stage", ["offered", "taken", "dropped"])
@async_test
async def test_one_the_session_ends_on_is_never_lost_in_silence(notes: Path, stage: str) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.sync() if stage == "offered" else e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        got = await waiting
        if stage == "dropped":
            live = next(s for s in e.api.core.agents.sessions if s.id == e.session.id)
            assert live.link is not None
            live.link._settle(got["id"], entered=False)  # and before it can be pasted:
        await e.api.agent_sessions.stop(e.session.id)
        if stage == "offered":
            with pytest.raises(ValueError, match="has ended"):
                await asking
            assert not e.told()
        else:
            assert await asking is Delivery.QUEUED
            await until(lambda: bool(e.told()))
            assert "ended before" in e.told()[0] and "why?" in e.told()[0]
        assert not e.typed() and e.session.label not in {log.label for log in e.api.core.agents.logs()}


@async_test
async def test_an_answer_that_got_lost_is_given_again(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        question = await waiting
        assert (await e.mod.sync(take=question["id"]))["question"] == question
        assert await asking is Delivery.QUEUED


@async_test
async def test_one_taken_by_an_adapter_that_starts_again_is_reported_not_repeated(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        await waiting
        assert await asking is Delivery.QUEUED
        again = Mod(e.mod.channel, load="l2")
        polling = asyncio.create_task(again.sync())
        await until(lambda: bool(e.told()))
        assert "Can't tell" in e.told()[0] and "why?" in e.told()[0]
        with pytest.raises(AssertionError, match="taken over"):  # the old one says nothing now, and slows down
            await e.mod.sync("working")
        assert e.state is HarnessState.IDLE and not e.typed()
        polling.cancel()


@async_test
async def test_questions_are_taken_in_order_while_earlier_ones_wait_to_enter(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take("working"))
        await asyncio.sleep(0.02)
        asking = [e.ask("one"), e.ask("two")]
        assert (await waiting)["text"] == " one"
        assert (await e.mod.take("working"))["text"] == " two"
        assert await asyncio.gather(*asking) == [Delivery.QUEUED] * 2


@pytest.mark.security
@async_test
async def test_what_an_agent_asks_is_only_ever_pasted(notes: Path) -> None:
    async with linked(notes) as e:
        polling = asyncio.create_task(e.mod.sync())
        await asyncio.sleep(0.02)
        live = next(s for s in e.api.core.agents.sessions if s.id == e.session.id)
        with acting(live.owner):
            assert await e.api.agent_sessions.ask(e.session.id, "do it") is Delivery.PASTED
        assert not polling.done()
        polling.cancel()


@pytest.mark.usefixtures("reloads_plugins")
@async_test
async def test_a_reload_loses_and_repeats_nothing(notes: Path) -> None:
    async with linked(notes) as e:
        waiting = asyncio.create_task(e.mod.take())
        await asyncio.sleep(0.02)
        asking = e.ask("why?")
        question, _ = await asyncio.gather(waiting, e.api.commands.run(config_reload.name))
        assert await asking is Delivery.QUEUED and question["text"] == " why?"
        assert e.state is HarnessState.IDLE and not e.typed()


# --- state ------------------------------------------------------------------------------------------


@async_test
async def test_its_state_is_the_newest_it_told_until_it_goes_away(notes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async with linked(notes) as e:
        assert e.state is None
        first = asyncio.create_task(e.mod.sync("working"))
        await until(lambda: e.state is HarnessState.WORKING)
        second = asyncio.create_task(e.mod.sync("needs-you"))
        await until(lambda: e.state is HarnessState.NEEDS_YOU)
        assert await first == {"offer": None, "question": None}  # the newer call ended it
        await e.mod.sync("idle", seq=1)  # one that was held up on the way
        assert e.state is HarnessState.NEEDS_YOU
        monkeypatch.setattr(harness_link, "LOST_SECONDS", 0.05)
        await e.mod.channel.close()
        await second
        await until(lambda: e.state is None)
        assert [r.event.state for r in logged(e.api, HarnessStateChanged)] == [
            HarnessState.WORKING, HarnessState.NEEDS_YOU, None]


@async_test
async def test_the_mode_line_shows_it(notes: Path) -> None:
    async with linked(notes) as e:
        def shown(id: ViewId) -> str:
            view = e.d.view_frame(id)
            return "".join(r.text for r in view.mode_line or ()) if view is not None else ""

        layout, name = client(e.api).layout, e.session.label.removeprefix("agent:")
        code, terminal = layout.active, e.api.agent_sessions.terminal(e.session.id)
        assert terminal is not None
        own = layout.open(terminal.buffer, focus=False)
        polling = asyncio.create_task(e.mod.sync("needs-you"))
        await until(lambda: f"[{name} needs you]" in shown(code.id) and "[needs you]" in shown(own.id))
        polling.cancel()


@pytest.mark.parametrize("calls", [False, True])
@async_test
async def test_an_adapter_that_never_calls_is_reported(notes: Path, monkeypatch: pytest.MonkeyPatch, calls: bool) -> None:
    monkeypatch.setattr(harness_link, "SILENT_SECONDS", 0.1)
    async with linked(notes) as e:
        polling = asyncio.create_task(e.mod.sync()) if calls else None
        await asyncio.sleep(0.2)
        def warned(live: bool) -> bool:
            return any("add-on" in n.text for n in e.api.notifications.history(live=live))

        assert warned(live=False) is not calls
        polling = polling or asyncio.create_task(e.mod.sync())
        await until(lambda: not warned(live=True))  # it was only late
        polling.cancel()


@async_test
async def test_one_still_in_its_list_of_conversations_is_not_reported(notes: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness_link, "SILENT_SECONDS", 0.1)
    async with linked(notes) as e:
        polling = asyncio.create_task(e.mod.sync())
        await asyncio.sleep(0.02)
        _, start = await launched(e.api, notes, fake(notes, Linked), resume=True)
        await Mod.of(e.api, start)
        await asyncio.sleep(0.2)
        assert not any("add-on" in n.text for n in e.api.notifications.history())
        polling.cancel()


# --- who may call it --------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_only_a_linked_harness_is_offered_it_and_only_there_it_answers(notes: Path) -> None:
    async with linked(notes) as e:
        assert {s.name: s.audience for s in e.mod.channel.tools()}[HARNESS_SYNC] is Audience.HARNESS
        _, start = await launched(e.api, notes, fake(notes, Adapter))
        other = Mod(await bind(e.api, token_of(start), start["pid"]))
        assert HARNESS_SYNC not in {s.name for s in other.channel.tools()}
        with pytest.raises(AssertionError, match="no enabled tool"):
            await other.sync()


@pytest.mark.security
@pytest.mark.parametrize("bad", [{"state": "root"}, {"seq": 0}, {"load": ""}, {"extra": 1}, {"take": "x" * 65}])
@async_test
async def test_a_malformed_call_changes_nothing(notes: Path, bad: dict[str, Any]) -> None:
    async with linked(notes) as e:
        with pytest.raises(AssertionError, match="is_error=True"):
            await e.mod.sync(**bad)
        assert e.state is None


@async_test
async def test_its_calls_wake_no_agent_and_take_no_slot(notes: Path) -> None:
    async with linked(notes) as e:
        polling = asyncio.create_task(e.mod.sync())
        await asyncio.sleep(0.02)
        assert not logged(e.api, AgentToolCalled)
        live = next(s for s in e.api.core.agents.sessions if s.id == e.session.id)
        assert not live._slots.locked() and "sync" not in str(live.log.buffer.text)
        polling.cancel()
