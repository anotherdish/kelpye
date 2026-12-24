"""Completion in a Buffer (completion/interfaces): when it asks, the popup's
keys, accepting, closing, and the documentation float."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest

from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.completion.interfaces import AUTO, DELAY, DOCS, DOCUMENTATION, MENU, POPUP, MenuAction
from kelpye_core_plugins.completion.interfaces.commands import completion, completion_accept
from kelpye_core_plugins.lang.interfaces.requests import (
    CompletionItem,
    CompletionList,
    Completions,
    Doc,
    ResolveCompletion,
    TriggerKind,
)
from tests import own_init
from tests.unit.fakes.providers import FakeProvider, Gated, Reply
from tests.unit.interfaces.harness import Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import until


def word_start(req: Completions) -> Position:
    line = req.buffer.text.line(req.position.line)
    col = req.position.col
    while col and (line[col - 1].isalnum() or line[col - 1] == "_"):
        col -= 1
    return Position(req.position.line, col)


def words(*labels: str, incomplete: bool = False, **item: Any) -> Callable[[Completions], CompletionList]:
    """Items replacing the word before the asked position."""

    def reply(req: Completions) -> CompletionList:
        r = Range(word_start(req), req.position)
        return CompletionList(tuple(CompletionItem(label=lb, edit=TextEdit(r, lb), **item) for lb in labels),
                              incomplete)

    return reply


def setup(api: UserApi) -> None:
    own_init.activate(api)
    api.values.set(DELAY, 0.0)


@asynccontextmanager
async def editing(text: str = "") -> AsyncIterator[tuple[UserApi, Driver, View, Buffer]]:
    async with core(setup) as (api, d):
        assert d is not None
        b = api.buffers.create("t-completion", text=text)
        v = view(api)
        v.show(b)
        await d.press("i")
        yield api, d, v, b


def provider(api: UserApi, reply: Reply[CompletionList], name: str = "words", **script: Any) -> FakeProvider:
    return FakeProvider(api, name, {Completions: reply, **script})


def popup(api: UserApi) -> View | None:
    client = api.active_client()
    assert client is not None
    return next((f for f in client.layout.floats() if f.buffer.name == POPUP), None)


def docs(api: UserApi) -> View | None:
    client = api.active_client()
    assert client is not None
    return next((f for f in client.layout.floats() if f.buffer.name == DOCS), None)


def rows(api: UserApi) -> list[str]:
    p = popup(api)
    return [] if p is None else str(p.buffer.text).split("\n")


async def opened(api: UserApi) -> list[str]:
    await until(lambda: popup(api) is not None)
    return rows(api)


async def closed(api: UserApi) -> None:
    await until(lambda: popup(api) is None)


# --- when it asks ---------------------------------------------------------------------


@async_test
async def test_auto_after_min_prefix_and_delay() -> None:
    async with editing() as (api, d, _v, b):
        p = provider(api, words("foo", "foobar"))
        await d.type("f")
        assert p.asked == []
        api.in_scope(b).values.set(DELAY, 0.3)
        await d.type("o")
        assert p.asked == []  # waiting for the delay
        await until(lambda: len(p.asked) == 1)
        [req] = p.asked_of(Completions)
        assert req.position == Position(0, 2)
        assert any(r.startswith("foo") for r in await opened(api))


@async_test
async def test_not_in_prompt_or_readonly() -> None:
    async with editing("fo") as (api, d, v, b):
        p = provider(api, words("foo"))
        await d.press("ESC")
        await d.press("M-x")
        await d.type("sav")
        await d.press("C-g")
        b.set_read_only(True)
        with pytest.raises(ValueError, match="read-only"):
            await api.commands.run(completion, view=v)
        assert p.asked == []


@async_test
async def test_not_for_agent_typing() -> None:
    async with editing() as (api, _d, v, _b):
        p = provider(api, words("foo"))
        bot = api.child("bot", label="agent:bot")
        with bot.acting():
            await api.commands.run("text-insert", view=v, text="fo")
        await api.commands.run("text-insert", view=v, text="o", chosen=True)  # source is the user Plugin's code
        assert p.asked == []


@async_test
async def test_nonword_char_asks_typed() -> None:
    async with editing() as (api, d, _v, _b):
        p = provider(api, words("bar"))
        await d.type("a.")
        await until(lambda: len(p.asked) == 1)
        [req] = p.asked_of(Completions)
        assert req.trigger.kind is TriggerKind.TYPED and req.trigger.character == "."


@async_test
async def test_burst_one_ask_prior_cancelled() -> None:
    async with editing() as (api, d, _v, b):
        p = provider(api, words("foo"))
        api.in_scope(b).values.set(DELAY, 0.2)
        await d.type("foo")
        await until(lambda: len(p.asked) == 1)
        assert p.asked_of(Completions)[0].position == Position(0, 3)
        await d.press("ESC")
        await closed(api)
        api.in_scope(b).values.set(DELAY, 0.0)
        gate = Gated(words("foobar"))
        p.set(Completions, gate)
        await d.press("a")
        await d.type("b")
        await until(lambda: len(p.asked) == 2)
        await d.type("c")
        await until(lambda: len(p.asked) == 3 and len(p.cancelled) == 1)
        assert p.cancelled[0] is p.asked[1]


# --- while open -----------------------------------------------------------------------


@async_test
async def test_narrow_locally_when_complete() -> None:
    async with editing() as (api, d, _v, _b):
        p = provider(api, words("foo", "foobar", "fizz"))
        await d.type("f")
        await d.type("o")
        assert len(await opened(api)) == 2
        await d.type("ob")
        await until(lambda: len(rows(api)) == 1)
        assert rows(api)[0].startswith("foobar")
        assert len(p.asked) == 1


@async_test
async def test_incomplete_reasks() -> None:
    async with editing() as (api, d, _v, _b):
        p = provider(api, words("foo", "foobar", incomplete=True))
        await d.type("fo")
        await opened(api)
        await d.type("o")
        await until(lambda: len(p.asked) == 2)
        assert p.asked_of(Completions)[1].trigger.kind is TriggerKind.INCOMPLETE


@async_test
async def test_incomplete_reasks_after_deleting() -> None:
    async with editing() as (api, d, _v, _b):
        p = provider(api, words("foo", "foobar", incomplete=True))
        await d.type("foo")
        await opened(api)
        await until(lambda: p.asked_of(Completions)[-1].position == Position(0, 3))
        await d.press("DEL")
        await until(lambda: p.asked_of(Completions)[-1].position == Position(0, 2))


@async_test
async def test_an_answer_stands_when_someone_else_edits_above() -> None:
    async with editing("top\n") as (api, d, v, b):
        gate = Gated(words("foobar"))
        p = provider(api, gate)
        await d.press("ESC")
        await d.press("j")
        await d.press("i")
        await d.type("fo")
        await until(lambda: len(p.asked) == 1)
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "new\n")])
        gate.open()
        assert any(r.startswith("foobar") for r in await opened(api))
        await d.press("TAB")
        assert str(b.text) == "new\ntop\nfoobar" and v.selections.main.head == Position(2, 6)


@async_test
async def test_enter_accepts_and_once_typed_in_full_does_what_the_key_does() -> None:
    async with editing() as (api, d, _v, b):
        keys = api.settings.find(f"{MENU}.keys")
        assert keys is not None
        api.values.set(keys, {"RET": MenuAction.ENTER})
        provider(api, words("foobar"))
        await d.type("foo")
        await opened(api)
        await d.press("RET")
        assert str(b.text) == "foobar"
        await d.press("RET f o o b a r")
        await opened(api)
        await d.press("RET")
        assert str(b.text) == "foobar\nfoobar\n"


@async_test
async def test_at_point_invoked() -> None:
    async with editing() as (api, d, _v, b):
        api.in_scope(b).values.set(AUTO, False)
        p = provider(api, words("foo"))
        await d.type("f")
        assert p.asked == []
        await d.press("C-n")
        await until(lambda: len(p.asked) == 1)
        assert p.asked_of(Completions)[0].trigger.kind is TriggerKind.INVOKED
        await opened(api)


@async_test
async def test_attachment_only_while_open() -> None:
    async with editing() as (api, d, _v, _b):
        provider(api, words("foo"))
        client = api.active_client()
        assert client is not None
        assert client.keyboard.where_is(completion_accept) == []
        await d.type("fo")
        await opened(api)
        assert client.keyboard.where_is(completion_accept)
        await d.press("C-e")
        await closed(api)
        assert client.keyboard.where_is(completion_accept) == []


@async_test
async def test_tab_falls_through_when_closed() -> None:
    async with editing() as (api, d, _v, b):
        provider(api, words("foo"))
        await d.press("TAB")
        assert str(b.text) not in ("", "foo") and str(b.text).strip() == ""


@async_test
async def test_select_wraps() -> None:
    async with editing() as (api, d, _v, b):
        provider(api, words("foo", "fob", "fog"))
        await d.type("fo")
        assert len(await opened(api)) == 3
        first = rows(api)[0].split()[0]
        last = rows(api)[-1].split()[0]
        await d.press("C-p")
        await d.press("TAB")
        assert str(b.text) == last
        await d.press("ESC")
        await d.press("c c")
        await d.type("fo")
        await opened(api)
        await d.press("<down> <down> <down>")
        await d.press("TAB")
        assert str(b.text) == first


@async_test
async def test_tab_cy_accept() -> None:
    async with editing() as (api, d, _v, b):
        provider(api, words("foobar"))
        await d.type("fo")
        await opened(api)
        await d.press("TAB")
        assert str(b.text) == "foobar"
        await closed(api)
        await d.type(" fo")
        await opened(api)
        await d.press("C-y")
        assert str(b.text) == "foobar foobar"


@async_test
async def test_ce_dismiss() -> None:
    async with editing() as (api, d, _v, b):
        provider(api, words("foobar"))
        await d.type("fo")
        await opened(api)
        await d.press("C-e")
        await closed(api)
        assert str(b.text) == "fo"


@async_test
async def test_ret_and_esc_unbound() -> None:
    async with editing() as (api, d, v, b):
        provider(api, words("foobar"))
        await d.type("fo")
        await opened(api)
        await d.press("RET")
        assert str(b.text) == "fo\n"
        await closed(api)
        await d.type("fo")
        await opened(api)
        await d.press("ESC")
        await closed(api)
        assert str(b.text) == "fo\nfo" and v.key_state is not None and v.key_state.name == "normal"


@async_test
async def test_accept_maps_edit_and_extra_edits() -> None:
    async with editing("x\n") as (api, d, _v, b):
        imp = TextEdit(Range(Position(0, 0), Position(0, 0)), "import foo\n")
        provider(api, words("foobar", extra_edits=(imp,)))
        await d.press("ESC")
        await d.press("j")
        await d.press("i")
        await d.type("fo")
        await opened(api)
        await d.type("ob")  # narrowed locally: the item's edit is against the older version
        await d.press("TAB")
        assert str(b.text) == "import foo\nx\nfoobar"


@async_test
async def test_accept_one_undo_step_with_insert() -> None:
    async with editing("a") as (api, d, _v, b):
        provider(api, words("foobar"))
        await d.press("ESC")
        await d.press("A")
        await d.type(" fo")
        await opened(api)
        await d.press("TAB")
        await d.press("ESC")
        assert str(b.text) == "a foobar"
        await d.press("u")
        assert str(b.text) == "a"


@async_test
async def test_accept_resolves_first() -> None:
    async with editing("x ") as (api, d, _v, b):
        imp = TextEdit(Range(Position(0, 0), Position(0, 0)), "use foo; ")

        def resolve(req: ResolveCompletion) -> CompletionItem:
            from dataclasses import replace
            return replace(req.item, extra_edits=(imp,))

        p = FakeProvider(api, "words", {Completions: words("foobar"), ResolveCompletion: resolve})
        await d.press("ESC")
        await d.press("A")
        await d.type("fo")
        await opened(api)
        await d.press("TAB")
        assert str(b.text) == "use foo; x foobar"
        assert p.asked_of(ResolveCompletion)


# --- closing --------------------------------------------------------------------------


@async_test
async def test_close_triggers() -> None:
    async with editing() as (api, d, v, _b):
        provider(api, words("foo", "foobar"))
        await d.type("fo")
        await opened(api)
        await d.press("SPC")  # the cursor leaves the word
        await closed(api)
        await d.type("fo")
        await opened(api)
        await d.press("C-g")
        await closed(api)
        await d.type("o")
        await opened(api)
        v.show(api.buffers.create("t-other"))
        await closed(api)


@async_test
async def test_zero_items_close() -> None:
    async with editing() as (api, d, _v, _b):
        provider(api, words("foo"))
        await d.type("fo")
        await opened(api)
        await d.type("x")
        await closed(api)


# --- what it shows --------------------------------------------------------------------


@async_test
async def test_providers_merged_labelled() -> None:
    async with editing() as (api, d, _v, _b):
        provider(api, words("foo"), name="alpha")
        provider(api, words("fob"), name="beta")
        await d.type("fo")
        await until(lambda: len(rows(api)) == 2)
        shown = rows(api)
        assert any(r.startswith("foo") and r.endswith("[alpha]") for r in shown), shown
        assert any(r.startswith("fob") and r.endswith("[beta]") for r in shown), shown


@async_test
async def test_literal_query() -> None:
    async with editing() as (api, d, _v, _b):
        def bang(req: Completions) -> CompletionList:
            line = req.buffer.text.line(req.position.line)
            start = line.rfind("!", 0, req.position.col)
            r = Range(Position(req.position.line, max(start, 0)), req.position)
            return CompletionList((CompletionItem(label="!important", edit=TextEdit(r, "!important")),))

        provider(api, bang)
        await d.type("!im")
        await until(lambda: any(r.startswith("!important") for r in rows(api)))


@async_test
async def test_docs_beside_toggle() -> None:
    async with editing() as (api, d, v, b):
        def resolve(req: ResolveCompletion) -> CompletionItem:
            from dataclasses import replace
            return replace(req.item, doc=Doc(f"about {req.item.label}"))

        FakeProvider(api, "words", {Completions: words("foobar"), ResolveCompletion: resolve})
        await d.type("fo")
        await opened(api)
        await until(lambda: docs(api) is not None)
        dv = docs(api)
        assert dv is not None and "about foobar" in str(dv.buffer.text)
        pv = popup(api)
        assert pv is not None
        await until(lambda: d.frame is not None and d.view_frame(dv.id) is not None)
        pf, df = d.view_frame(pv.id), d.view_frame(dv.id)
        assert pf is not None and df is not None
        assert df.area.left >= pf.area.left + pf.area.width or df.area.left + df.area.width <= pf.area.left
        await d.press("C-e")
        await until(lambda: docs(api) is None)
        api.in_scope(v).values.set(DOCUMENTATION, False)
        await d.type("o")
        await opened(api)
        assert docs(api) is None
        assert str(b.text) == "foo"


@async_test
async def test_popup_unfocusable() -> None:
    async with editing() as (api, d, v, _b):
        provider(api, words("foo"))
        await d.type("fo")
        await opened(api)
        p = popup(api)
        assert p is not None
        assert api.settings.get(FOCUSABLE, p) is False
        client = api.active_client()
        assert client is not None and client.view is v


@async_test
async def test_dot_repeats_accepted_completion() -> None:
    async with editing() as (api, d, _v, b):
        p = provider(api, words("foobar"))
        await d.type("fo")
        await opened(api)
        await d.press("TAB")
        await d.press("ESC")
        await d.press(".")
        assert str(b.text) == "foobafoobarr"  # "foobar" again, before the cursor
        assert len(p.asked) == 1  # replayed text isn't the user's typing
