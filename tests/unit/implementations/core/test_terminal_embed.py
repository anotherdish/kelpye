"""Terminal Embeds, core side: drawn into the Frame, never sent to a Client,
rows converted once per identity (implementations/core/embeds.py, frame.py).
"""

from __future__ import annotations

from typing import Any

from kelpye.implementations.core.embeds import MAX_CLUSTER_CHARS, TerminalEmbedImpl
from kelpye.interfaces.ui.client import EmbedClose, EmbedOpen
from kelpye.interfaces.ui.embed import EmbedInstance, Terminal, TerminalHandler, TermScreen, TermSpan
from tests.unit.implementations.core.presentation_helpers import client, text, view_frame
from tests.unit.interfaces.harness import async_test, view


def screen(rows: list[str], cols: int) -> TermScreen:
    return TermScreen(cols, tuple((TermSpan(r.ljust(cols)),) for r in rows))


class Calls(TerminalHandler):
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def on_ready(self, instance: EmbedInstance) -> None:
        self.calls.append(("ready", instance))

    def on_gone(self, instance: EmbedInstance, reason: str) -> None:
        self.calls.append(("gone", reason))


@async_test
async def test_unchanged_rows_are_converted_once() -> None:
    async with client() as (api, _):
        term = api.embed(Terminal("t"))
        assert isinstance(term, TerminalEmbedImpl)
        first = screen(["a", "b"], 4)
        term.show(first)
        kept = term.lines[0]
        term.show(TermScreen(4, (first.rows[0], (TermSpan("c   "),))))
        assert term.lines[0] is kept
        assert [ln.text for ln in term.lines] == ["a", "c"]


@async_test
async def test_a_terminal_is_drawn_by_the_core_and_never_sent_to_the_client() -> None:
    async with client() as (api, rec):
        calls = Calls()
        v = view(api)
        term = api.embed(Terminal("t"), calls)
        v.set_embed(term)
        term.show(screen(["hello"], 5))
        frame = await rec.refresh()
        vf = view_frame(frame, v.id)
        assert text(vf.lines[0]) == "hello" and vf.embeds == () and vf.gutter_width == 0
        await rec.wait_for(lambda: calls.calls == [("ready", EmbedInstance(term.id, v.id))])
        v.set_embed(None)
        await rec.refresh()
        await rec.wait_for(lambda: calls.calls[-1:] == [("gone", "removed")])
        assert not [m for m in rec.log if isinstance(m, (EmbedOpen, EmbedClose)) and m.embed == term.id]


@async_test
async def test_unsafe_clusters_keep_their_width() -> None:
    async with client() as (api, _):
        term = api.embed(Terminal("t"))
        assert isinstance(term, TerminalEmbedImpl)
        long = "e" + "́" * MAX_CLUSTER_CHARS  # one Cell
        family = "\U0001f468‍\U0001f469"  # joined: kept, two Cells
        term.show(TermScreen(6, ((TermSpan(f"a‍b{long}{family}x"),),)))
        assert term.lines[0].text == "�b�" + family + "x"
