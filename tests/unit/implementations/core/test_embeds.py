"""Embeds, core side: EmbedOpen/EmbedClose around Frames, placements,
EmbedBlock rows and labels, reports, handlers, Page messages, Screencast
frames and assets (implementations/core/embeds.py, frame.py, session.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.ui.client import (
    CHUNK_BYTES,
    AssetChunk,
    AssetError,
    AssetRequest,
    BrowserAnswer,
    BrowserAsk,
    BrowserAskKind,
    Clipboard,
    EmbedClose,
    EmbedGone,
    EmbedMessage,
    EmbedOpen,
    EmbedPost,
    EmbedReady,
    Exit,
    Frame,
    OpenImage,
    ScreencastFrame,
)
from kelpye.interfaces.ui.decoration import EmbedBlock
from kelpye.interfaces.ui.embed import (
    MAX_MESSAGE_JSON_BYTES,
    Asset,
    EmbedInstance,
    Image,
    Page,
    PageHandler,
    Screencast,
)
from kelpye.interfaces.ui.view import ViewId
from tests.unit.implementations.core.presentation_helpers import (
    Recorder,
    attach,
    client,
    line_at,
    png,
    view_frame,
)
from tests.unit.interfaces.harness import HELLO, async_test, view


def image() -> Image:
    return Image(png(), "image/png", "a dot")


def page(*, scripts: bool = True, data: bytes = b"<p>hi</p>") -> Page:
    return Page({"index.html": Asset(data, "text/html")}, "a page", scripts=scripts)


class Calls(PageHandler):
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def on_ready(self, instance: EmbedInstance) -> None:
        self.calls.append(("ready", instance))

    def on_gone(self, instance: EmbedInstance, reason: str) -> None:
        self.calls.append(("gone", reason))

    def on_message(self, instance: EmbedInstance, message: Any) -> None:
        self.calls.append(("message", message))


async def settle(d: Recorder) -> None:
    await d.refresh()
    await asyncio.sleep(0.01)  # handler tasks


def placements(frame: Frame) -> list[tuple[str, str]]:
    return [(p.embed, vf.view) for vf in (*frame.views, *frame.floats) for p in vf.embeds]


# --- lifecycle -----------------------------------------------------------------------------


@async_test
async def test_embed_open_comes_before_the_frame_that_places_it() -> None:
    async with client() as (api, d):
        v = view(api)
        e = api.embed(image())
        v.set_embed(e)
        frame = await d.refresh()
        opens = d.of(EmbedOpen)
        assert len(opens) == 1 and opens[0].embed == e.id and opens[0].revision == 1
        assert opens[0].alt == "a dot" and opens[0].label is None
        assert isinstance(opens[0].content, OpenImage)
        assert opens[0].content.image.sha256 == hashlib.sha256(png()).hexdigest()
        first_placing = next(i for i, m in enumerate(d.log) if isinstance(m, Frame) and placements(m))
        assert d.log.index(opens[0]) < first_placing
        vf = view_frame(frame, v.id)
        assert vf.embeds[0].area == vf.embeds[0].clip
        assert vf.embeds[0].area.height == vf.area.height - 1  # all but the mode line
        assert frame.cursor is None  # the Embed covers the text


@async_test
async def test_embed_close_when_nothing_places_it() -> None:
    async with client() as (api, d):
        v = view(api)
        c = api.active_client()
        assert c is not None
        other = c.layout.split(v, focus=False)
        e = api.embed(image())
        v.set_embed(e)
        other.set_embed(e)
        await d.refresh()
        assert len(d.of(EmbedOpen)) == 1
        other.set_embed(None)
        await d.refresh()
        assert d.of(EmbedClose) == [EmbedClose(e.id, other.id)]
        v.set_embed(None)
        await d.refresh()
        assert d.of(EmbedClose)[-1] == EmbedClose(e.id, None)


@async_test
async def test_a_client_that_cannot_draw_the_kind_gets_no_instance() -> None:
    async with client(hello=HELLO) as (api, d):
        v = view(api)
        v.set_embed(api.embed(image()))
        frame = await d.refresh()
        assert d.of(EmbedOpen) == [] and placements(frame) == []


@async_test
async def test_a_client_attaching_later_gets_embed_open_first() -> None:
    async with client() as (api, d):
        e = api.embed(image())
        b = api.buffers.create("b", text="x")
        view(api).show(b)
        api.decoration_layer(b, "plots").replace([EmbedBlock(0, e.id, 2)], version=b.version)
        await d.refresh()
        late = await attach(api)  # its first View shows b, so the block places e there
        try:
            assert isinstance(late.log[0], EmbedOpen) and late.log[0].embed == e.id
            assert isinstance(late.log[1], Frame)
        finally:
            await late.close()


@async_test
async def test_update_opens_a_new_revision_and_needs_ready_again() -> None:
    async with client() as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedReady(e.id, v.id, 1))
        await settle(d)
        assert e.instances() == [EmbedInstance(e.id, v.id)]
        e.update(page(data=b"<p>new</p>"))
        await d.refresh()
        assert [o.revision for o in d.of(EmbedOpen)] == [1, 2]
        assert e.instances() == []
        await d.session.report(EmbedReady(e.id, v.id, 1))  # a stale revision is ignored
        await settle(d)
        assert e.instances() == []
        await d.session.report(EmbedReady(e.id, v.id, 2))
        await settle(d)
        assert [c for c, _ in handler.calls] == ["ready", "ready"]


@async_test
async def test_closing_the_view_ends_the_instance() -> None:
    async with client() as (api, d):
        handler = Calls()
        c = api.active_client()
        assert c is not None
        other = c.layout.split(view(api), focus=False)
        e = api.embed(page(), handler)
        other.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedReady(e.id, other.id, 1))
        await settle(d)
        c.layout.close(other)
        await settle(d)
        assert d.of(EmbedClose)[-1] == EmbedClose(e.id, None)
        assert handler.calls[-1] == ("gone", "view-closed")


@async_test
async def test_the_owner_going_away_closes_its_embeds() -> None:
    async with client() as (api, d):
        child = api.child("tool")
        e = child.embed(image())
        view(api).set_embed(e)
        await d.refresh()
        child.close()
        frame = await d.refresh()
        assert d.of(EmbedClose)[-1] == EmbedClose(e.id, None)
        assert placements(frame) == [] and view(api).embed is None


@async_test
async def test_web_views_are_capped_per_client() -> None:
    async with client(lambda api: api.values.set(cs.EMBEDS_MAX_WEB_VIEWS, 1)) as (api, d):
        c = api.active_client()
        assert c is not None
        other = c.layout.split(view(api), focus=False)
        a, b = api.embed(page()), api.embed(page())
        view(api).set_embed(a)
        other.set_embed(b)
        frame = await d.refresh()
        assert [o.embed for o in d.of(EmbedOpen)] == [a.id]
        assert placements(frame) == [(a.id, view(api).id)]


# --- reports ---------------------------------------------------------------------------------


@async_test
async def test_reports_for_unknown_embeds_views_or_instances_are_dropped() -> None:
    async with client() as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        unplaced = api.embed(page(), handler)
        view(api).set_embed(e)
        await d.refresh()
        await d.session.report(EmbedReady(unplaced.id, view(api).id, 1))
        await d.session.report(EmbedReady(e.id, ViewId("v999"), 1))
        await d.session.report(EmbedReady("nope", view(api).id, 1))  # type: ignore[arg-type]
        await settle(d)
        assert handler.calls == []


@async_test
async def test_embed_gone_stops_placing_the_instance() -> None:
    async with client() as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedReady(e.id, v.id, 1))
        await d.session.report(EmbedGone(e.id, v.id, "crashed\x1b"))
        await settle(d)
        frame = await d.refresh()
        assert placements(frame) == []
        assert handler.calls == [("ready", EmbedInstance(e.id, v.id)), ("gone", "crashed^[")]
        assert e.instances() == []


@async_test
async def test_an_instance_that_fails_before_it_is_ready_tells_its_owner() -> None:
    async with client() as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedGone(e.id, v.id, "out of memory"))
        await settle(d)
        assert handler.calls == [("gone", "out of memory")]
        v.set_embed(None)  # the instance already ended: nothing more
        await settle(d)
        assert handler.calls == [("gone", "out of memory")]


@async_test
async def test_detaching_ends_instances() -> None:
    async with client() as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        late = await attach(api)
        lv = api.active_client().view  # type: ignore[union-attr]
        lv.set_embed(e)
        await late.refresh()
        await late.session.report(EmbedReady(e.id, lv.id, 1))
        await settle(late)
        await late.close()
        await asyncio.sleep(0.01)
        assert handler.calls[-1] == ("gone", "detached")


# --- Page messages -----------------------------------------------------------------------------


@async_test
async def test_post_reaches_only_ready_instances() -> None:
    async with client() as (api, d):
        e = api.embed(page(), Calls())
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        e.post({"before": "ready"})
        await d.session.report(EmbedReady(e.id, v.id, 1))
        await settle(d)
        e.post({"a": 1})
        await d.refresh()
        assert d.of(EmbedPost) == [EmbedPost(e.id, v.id, '{"a":1}')]
        with pytest.raises(ValueError):
            e.post("x" * MAX_MESSAGE_JSON_BYTES)
        with pytest.raises(TypeError):
            api.embed(page(scripts=False)).post(1)


@async_test
async def test_page_messages_are_checked_and_rate_limited() -> None:
    async with client(lambda api: api.values.set(cs.EMBEDS_MESSAGE_RATE, 2)) as (api, d):
        handler = Calls()
        e = api.embed(page(), handler)
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedMessage(e.id, v.id, "1"))  # not ready yet: dropped
        await d.session.report(EmbedReady(e.id, v.id, 1))
        await d.session.report(EmbedMessage(e.id, v.id, json.dumps("x" * MAX_MESSAGE_JSON_BYTES)))
        await d.session.report(EmbedMessage(e.id, v.id, "not json"))
        for n in range(5):
            await d.session.report(EmbedMessage(e.id, v.id, json.dumps({"n": n})))
        await settle(d)
        assert handler.calls[1:] == [("message", {"n": 0}), ("message", {"n": 1})]


@async_test
async def test_handler_calls_run_one_at_a_time_in_order_as_the_owner() -> None:
    order: list[str] = []

    class Slow(PageHandler):
        async def on_ready(self, instance: EmbedInstance) -> None:
            await asyncio.sleep(0.02)
            order.append("ready")

        def on_message(self, instance: EmbedInstance, message: Any) -> None:
            order.append(f"message {message}")

    async with client() as (api, d):
        e = api.embed(page(), Slow())
        v = view(api)
        v.set_embed(e)
        await d.refresh()
        await d.session.report(EmbedReady(e.id, v.id, 1))
        await d.session.report(EmbedMessage(e.id, v.id, "1"))
        await d.session.report(EmbedMessage(e.id, v.id, "2"))
        await asyncio.sleep(0.1)
        assert order == ["ready", "message 1", "message 2"]


# --- Screencasts and assets ----------------------------------------------------------------------


@async_test
async def test_screencast_frames_follow_the_open() -> None:
    async with client() as (api, d):
        e = api.embed(Screencast("a screen"))
        e.push(png(), "image/png")  # before any instance: kept as the latest
        view(api).set_embed(e)
        await d.refresh()
        opened = d.log.index(d.of(EmbedOpen)[0])
        assert opened < d.log.index(d.of(ScreencastFrame)[0])  # bulk, behind the main queue
        e.push(png(2, 2), "image/png")
        await d.wait_for(lambda: len(d.of(ScreencastFrame)) == 2)
        with pytest.raises(ValueError):
            e.push(b"not an image", "image/png")
        with pytest.raises(ValueError):
            e.push(png(), "image/gif")


@async_test
async def test_assets_are_served_in_chunks() -> None:
    data = bytes(range(256)) * (CHUNK_BYTES // 256 * 2 + 3)
    async with client() as (api, d):
        e = api.embed(page(data=data))
        view(api).set_embed(e)
        await d.refresh()
        sha = hashlib.sha256(data).hexdigest()
        await d.session.report(AssetRequest(sha))
        await d.session.report(AssetRequest(sha))  # already being sent: ignored
        await d.wait_for(lambda: sum(len(c.data) for c in d.of(AssetChunk)) >= len(data))
        chunks = d.of(AssetChunk)
        assert all(len(c.data) <= CHUNK_BYTES for c in chunks) and len(chunks) == 3
        assert b"".join(c.data for c in chunks) == data
        await d.session.report(AssetRequest("0" * 64))
        await d.wait_for(lambda: bool(d.of(AssetError)))


@async_test
async def test_a_browser_ask_that_cannot_be_shown_safely_is_refused_at_once() -> None:
    from kelpye.interfaces.ui.embed import Browser

    async with client() as (api, d):
        e = api.embed(Browser("https://example.com", "the web"))
        v = view(api)
        v.set_embed(e)
        frame = await d.refresh()
        assert any("NOT SECURE" in "".join(r.text for r in b.runs) for b in frame.bars)  # the address row
        await d.session.report(BrowserAsk(7, e.id, v.id, BrowserAskKind.DOWNLOAD, "file:///etc", "f.zip"))
        await d.wait_for(lambda: BrowserAnswer(7, False) in d.outputs)


# --- EmbedBlocks -------------------------------------------------------------------------------------


@async_test
async def test_embed_blocks_reserve_rows_between_lines() -> None:
    async with client() as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="\n".join(f"l{n}" for n in range(40)))
        v.show(b)
        e = api.embed(image())
        api.decoration_layer(b, "plots").replace([EmbedBlock(1, e.id, 3)], version=b.version)
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert [(line.row, line.number) for line in vf.lines][:3] == [(0, 0), (1, 1), (5, 2)]
        assert len(vf.lines) == v.height - 3
        p = vf.embeds[0]
        assert (p.area.top, p.area.height, p.clip.top, p.clip.height) == (2, 3, 2, 3)
        v.scroll_to(1, row=2)  # line 1's text row and one block row scrolled out
        assert v.top_row == 2
        frame = await d.refresh()
        p = view_frame(frame, v.id).embeds[0]
        assert (p.area.top, p.clip.top, p.clip.height) == (-1, 0, 2)
        v.scroll_to(1, row=99)
        assert v.top_row == 3


@async_test
async def test_a_labelled_block_keeps_its_label_on_screen() -> None:
    async with client() as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="\n".join(f"l{n}" for n in range(40)))
        v.show(b)
        agent = api.child("agent", label="Agent")
        e = agent.embed(image())
        agent.decoration_layer(b, "plots").replace([EmbedBlock(0, e.id, 4)], version=b.version)
        frame = await d.refresh()
        vf = view_frame(frame, v.id)
        assert vf.gutter_width == 1  # widened to mark the block's rows
        label_rows = [bar for bar in frame.bars if "".join(r.text for r in bar.runs).strip() == "Agent"]
        assert [bar.area.top for bar in label_rows] == [1]
        gutter = [bar for bar in frame.bars if bar.area.width == 1 and bar.area.height == 5]
        assert gutter and gutter[0].style == label_rows[0].style
        p = vf.embeds[0]
        assert (p.area.top, p.clip.top, p.clip.height) == (2, 2, 4)  # never under the label row
        assert line_at(vf, 1).row == 6
        assert d.of(EmbedOpen)[0].label == "Agent"
        v.scroll_to(0, row=3)  # line 0's text, the label row and one Embed row scrolled out
        frame = await d.refresh()
        label_rows = [bar for bar in frame.bars if "".join(r.text for r in bar.runs).strip() == "Agent"]
        assert [bar.area.top for bar in label_rows] == [0]  # pinned to the top
        p = view_frame(frame, v.id).embeds[0]
        assert (p.area.top, p.clip.top, p.clip.height) == (-1, 1, 2)  # the pinned row is left out


@async_test
async def test_a_block_the_client_cannot_draw_shows_its_alt_text() -> None:
    async with client(hello=HELLO) as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="a\nb")
        v.show(b)
        e = api.embed(Image(png(), "image/png", "first\nsecond"))
        api.decoration_layer(b, "plots").replace([EmbedBlock(0, e.id, 3)], version=b.version)
        frame = await d.refresh()
        texts = [(bar.area.top, "".join(r.text for r in bar.runs).strip()) for bar in frame.bars]
        assert (1, "first") in texts and (2, "second") in texts
        assert placements(frame) == []


@async_test
async def test_reveal_counts_block_rows() -> None:
    async with client() as (api, d):
        v = view(api)
        b = api.buffers.create("b", text="\n".join(f"l{n}" for n in range(40)))
        v.show(b)
        e = api.embed(image())
        api.decoration_layer(b, "plots").replace([EmbedBlock(5, e.id, 10)], version=b.version)
        height = v.height
        v.reveal(P(height - 1, 0))  # without the block this line would already be visible
        frame = await d.refresh()
        numbers = [line.number for line in view_frame(frame, v.id).lines]
        assert numbers[-1] == height - 1 and v.top_line > 0


# --- the output boundary --------------------------------------------------------------------------


@async_test
async def test_session_output_makes_every_string_safe_except_the_clipboard() -> None:
    async with client() as (api, d):
        c = api.active_client()
        assert c is not None
        c.set_clipboard("keep\x1b")
        b = api.buffers.create("evil‮name", text="")
        view(api).show(b)
        frame = await d.refresh()
        ml = view_frame(frame, view(api).id).mode_line
        assert ml is not None and "evil<U+202E>name" in "".join(r.text for r in ml)
        assert Clipboard("keep\x1b") in d.outputs
        c.detach("bye\x1b")
        await d.wait_for(lambda: bool(d.of(Exit)))
        assert d.of(Exit) == [Exit("bye^[")]

