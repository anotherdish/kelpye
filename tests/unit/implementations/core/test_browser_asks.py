"""Browser asks, core side (implementations/core/browser_asks.py and the
Prompt's yielding asks in prompt.py).
"""

from __future__ import annotations

import asyncio

import pytest

from kelpye.implementations.core import browser_asks
from kelpye.implementations.core.browser_asks import safe_file_name, safe_origin
from kelpye.implementations.core.prompt import Preempted
from kelpye.interfaces.ui.client import BrowserAnswer, BrowserAsk, BrowserAskKind
from kelpye.interfaces.ui.embed import Browser
from kelpye.interfaces.ui.prompt import Candidate
from tests.unit.implementations.core.presentation_helpers import client
from tests.unit.interfaces.harness import async_test, editing, view


@pytest.mark.parametrize(
    ("origin", "shown"),
    [
        ("https://example.com", "https://example.com"),
        ("HTTPS://Example.COM:443/", "https://example.com"),
        ("http://example.com:8080/a?b#c", "http://example.com:8080"),
        ("https://google.com@evil.example", "https://evil.example"),
        ("https://\u0430pple.com", "https://xn--pple-43d.com"),  # Cyrillic a
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
        ("http://[::1]:5173", "http://[::1]:5173"),
        ("file:///etc/passwd", None),
        ("javascript:alert(1)", None),
        ("data:text/html,hi", None),
        ("https://", None),
        ("https://exa mple.com", None),
        ("https://example.com:99999", None),
        ("https://ex\u202eample.com", None),
        ("", None),
        (None, None),
        ("https://" + "a" * 5000 + ".com", None),
    ],
)
def test_safe_origin(origin: object, shown: str | None) -> None:
    assert safe_origin(origin) == shown


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\evil.exe", "evil.exe"),
        ("  two   words\t.txt ", "two words .txt"),
        ("inv\u202efdp.exe", "inv<U+202E>fdp.exe"),
        ("a\x1bb", "a^[b"),
        ("", "(unnamed)"),
        ("dir/", "(unnamed)"),
        ("..", "(unnamed)"),
        (None, "(unnamed)"),
    ],
)
def test_safe_file_name(name: object, shown: str) -> None:
    assert safe_file_name(name) == shown


def test_a_long_file_name_keeps_its_end() -> None:
    name = safe_file_name("invoice" + "x" * 200 + ".pdf.exe", width=40)
    assert len(name) <= 40 and name.startswith("invoice") and name.endswith(".pdf.exe") and "…" in name
    wide = safe_file_name("\u6f22" * 100 + ".txt", width=20)
    assert sum(2 if ch == "\u6f22" else 1 for ch in wide) <= 20 and wide.endswith(".txt")


@async_test
async def test_a_yielding_prompt_gives_way_and_accepts_only_after_its_delay() -> None:
    async with client(editing) as (api, d):
        c = api.core.clients.all()[0]
        prompt = c.prompt
        asking = asyncio.ensure_future(prompt.ask_yielding("q", [Candidate("deny", False)], accept_delay=10.0))
        await asyncio.sleep(0)
        assert prompt.active is not None and not prompt.free
        prompt.accept()  # too soon
        assert not asking.done()
        other = asyncio.ensure_future(prompt.read_text("Name: "))
        with pytest.raises(Preempted):
            await asking
        await asyncio.sleep(0)
        assert prompt.active is not None and prompt.active.label == "Name: "
        with pytest.raises(RuntimeError):
            await prompt.ask_yielding("q2", [], accept_delay=0.0)  # never preempts
        prompt.accept()
        assert await other == ""


@async_test
async def test_the_span_records_no_page_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_asks, "ACCEPT_DELAY", 0.0)
    async with client(editing) as (api, d):
        e = api.embed(Browser("https://example.com", "web"))
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        api.profile.start()
        await d.session.report(BrowserAsk(1, e.id, v.id, BrowserAskKind.DOWNLOAD, "https://secret.example", "x.zip"))
        c = api.active_client()
        assert c is not None
        await d.wait_for(lambda: c.prompt.active is not None)
        await d.press("RET")
        await d.wait_for(lambda: BrowserAnswer(1, False) in d.outputs)
        await asyncio.sleep(0.02)
        records = [r for root in api.profile.turns(limit=10**6) for r in api.profile.tree(root.id)]
        [span] = [r for r in records if r.name == "browser.ask"]
        attrs = dict(span.attrs)
        assert attrs["download"] is True and attrs["allow"] is False
        assert not any("secret" in str(v) or "x.zip" in str(v) for v in attrs.values())
