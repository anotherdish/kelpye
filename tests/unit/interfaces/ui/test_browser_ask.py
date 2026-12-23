"""Browser asks (ui/client.py ``BrowserAsk``, ui/embed.py ``Browser``): a
download or permission request is answered by the user through the core's
Prompt, safely. The test acts as the Client. Runs over the wire too.
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest

from kelpye.implementations.core import browser_asks
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.client import BrowserAnswer, BrowserAsk, BrowserAskKind, EmbedGone
from kelpye.interfaces.ui.embed import Browser, BrowserEmbed
from kelpye.interfaces.ui.prompt import ActivePrompt
from kelpye.interfaces.ui.view import View
from tests.unit.implementations.core.presentation_helpers import Recorder, attach, bar_texts, client
from tests.unit.interfaces.harness import async_test, editing, register, view

DOWNLOAD, PERMISSION = BrowserAskKind.DOWNLOAD, BrowserAskKind.PERMISSION


def setup(api: UserApi) -> None:
    editing(api)

    async def t_read(ctx: CommandContext) -> None:
        ctx.notify("read " + await ctx.prompt.read_text("Name: "))

    t_read = register(api, t_read, "t-read")
    api.keymap.bind(KeyBind("C-x r", t_read))


@asynccontextmanager
async def browsing(monkeypatch: pytest.MonkeyPatch, delay: float = 0.05) -> AsyncIterator[
        tuple[UserApi, Recorder, BrowserEmbed, View]]:
    monkeypatch.setattr(browser_asks, "ACCEPT_DELAY", delay)
    async with client(setup) as (api, d):
        e = api.embed(Browser("https://example.com", "the web"))
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        yield api, d, e, v


async def ask(d: Recorder, e: BrowserEmbed, v: View, request: int = 1, kind: BrowserAskKind = DOWNLOAD,
              origin: str = "https://example.com", detail: str = "f.zip") -> None:
    await d.session.report(BrowserAsk(request, e.id, v.id, kind, origin, detail))


def active(api: UserApi) -> ActivePrompt | None:
    c = api.active_client()
    assert c is not None
    return c.prompt.active


async def shown(api: UserApi, d: Recorder) -> ActivePrompt:
    await d.wait_for(lambda: active(api) is not None)
    p = active(api)
    assert p is not None
    return p


def answers(d: Recorder) -> list[BrowserAnswer]:
    return d.of(BrowserAnswer)


@async_test
async def test_an_ask_for_an_unknown_instance_gets_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await d.session.report(BrowserAsk(1, e.id, "nowhere", DOWNLOAD, "https://example.com", "f"))  # type: ignore[arg-type]
        await d.refresh()
        assert answers(d) == [] and active(api) is None


@async_test
async def test_an_ask_is_shown_with_deny_first(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v, detail="report.pdf")
        p = await shown(api, d)
        assert p.label.startswith("https://example.com wants to download report.pdf")
        assert [c.label for c in p.candidates] == ["deny", "allow"] and p.selected == 0
        await asyncio.sleep(0.06)
        await d.press("RET")
        await d.wait_for(lambda: answers(d) == [BrowserAnswer(1, False)])
        assert active(api) is None


@async_test
async def test_moving_to_allow_and_waiting_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v, kind=PERMISSION, detail="camera")
        p = await shown(api, d)
        assert p.label.startswith("https://example.com wants to use your camera")
        await d.press("C-n")
        await asyncio.sleep(0.06)
        await d.press("RET")
        await d.wait_for(lambda: answers(d) == [BrowserAnswer(1, True)])


@pytest.mark.security
@async_test
async def test_accepting_does_nothing_until_the_delay_has_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch, delay=10.0) as (api, d, e, v):
        await ask(d, e, v)
        await shown(api, d)
        await d.press("C-n")
        await d.press("RET")
        assert answers(d) == [] and active(api) is not None


@pytest.mark.security
@async_test
async def test_an_ask_waits_until_its_view_is_active(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        c = api.active_client()
        assert c is not None
        other = c.layout.split(v)  # focused; v's Browser is now elsewhere
        await d.refresh()
        await ask(d, e, v)
        await d.refresh()
        assert active(api) is None
        assert any("1 request waiting" in t for t in bar_texts(await d.refresh()))
        c.layout.focus(v)
        p = await shown(api, d)
        assert "example.com" in p.label
        assert not any("waiting" in t for t in bar_texts(await d.refresh()))
        assert other is not None


@async_test
async def test_a_command_prompt_preempts_an_ask_which_comes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v)
        await shown(api, d)
        await d.press("C-x r")
        p = await shown(api, d)
        assert p.label == "Name: "
        await d.type("bo")
        await d.press("RET")
        p = await shown(api, d)
        assert "example.com" in p.label and answers(d) == []


@async_test
async def test_an_ask_times_out_as_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(contract, "BROWSER_ASK_SECONDS", 0.2)
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v)
        await shown(api, d)
        await d.wait_for(lambda: answers(d) == [BrowserAnswer(1, False)])
        await d.wait_for(lambda: active(api) is None)


@async_test
async def test_the_instance_going_away_removes_the_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v)
        await shown(api, d)
        await d.session.report(EmbedGone(e.id, v.id, "crashed"))
        await d.wait_for(lambda: active(api) is None and answers(d) == [BrowserAnswer(1, False)])

    async with browsing(monkeypatch) as (api, d, e, v):
        c = api.active_client()
        assert c is not None
        c.layout.split(v, focus=False)
        await ask(d, e, v)
        await shown(api, d)
        c.layout.close(v)
        await d.wait_for(lambda: active(api) is None and answers(d) == [BrowserAnswer(1, False)])


@async_test
async def test_detaching_removes_the_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        d2 = await attach(api)
        c2 = api.active_client()
        assert c2 is not None
        v2 = c2.view
        v2.set_embed(e)
        await d2.refresh()
        await d2.session.report(BrowserAsk(1, e.id, v2.id, DOWNLOAD, "https://example.com", "f"))
        await d2.wait_for(lambda: c2.prompt.active is not None)
        await d2.close()
        await d.refresh()  # the core carries on
        assert active(api) is None


@pytest.mark.security
@async_test
async def test_asks_are_capped_and_refusals_mute_the_same_question(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        c = api.active_client()
        assert c is not None
        c.layout.split(v)  # v isn't active, so asks wait
        await d.refresh()
        for request in (1, 2, 3):
            await ask(d, e, v, request=request, detail=f"f{request}")
        await d.wait_for(lambda: answers(d) == [BrowserAnswer(3, False)])
        c.layout.focus(v)
        await shown(api, d)
        await asyncio.sleep(0.06)
        await d.press("RET")  # deny f1
        await d.wait_for(lambda: BrowserAnswer(1, False) in answers(d))
        await ask(d, e, v, request=4, detail="f1")
        await d.wait_for(lambda: BrowserAnswer(4, False) in answers(d))


@async_test
async def test_c_g_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v)
        await shown(api, d)
        await d.press("C-g")
        await d.wait_for(lambda: answers(d) == [BrowserAnswer(1, False)])


@pytest.mark.security
@async_test
async def test_page_text_is_made_safe_or_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with browsing(monkeypatch) as (api, d, e, v):
        await ask(d, e, v, request=1, origin="https://user:pw@exämple.com:8443/path?q=1",
                  detail="../../etc/inv‮exe.pdf")
        p = await shown(api, d)
        assert p.label == "https://xn--exmple-cua.com:8443 wants to download inv<U+202E>exe.pdf. "
        await d.press("C-g")
        await d.wait_for(lambda: BrowserAnswer(1, False) in answers(d))
        for request, origin, kind, detail in ((2, "file:///etc/passwd", DOWNLOAD, "f"),
                                              (3, "javascript:alert(1)", DOWNLOAD, "f"),
                                              (4, "https://example.com", PERMISSION, "Click allow to win"),
                                              (5, "https://", DOWNLOAD, "f")):
            await ask(d, e, v, request=request, kind=kind, origin=origin, detail=detail)
            await d.wait_for(lambda: BrowserAnswer(request, False) in answers(d))
        long = "x" * 300 + "\x1b[31m.exe"
        await ask(d, e, v, request=6, origin="https://example.com", detail=long)
        p = await shown(api, d)
        name = p.label.removeprefix("https://example.com wants to download ").removesuffix(". ")
        assert len(name) <= 80 and name.endswith(".exe") and "…" in name and "\x1b" not in name
