"""``lang-hover-show``: every Provider's hover, labelled and in rank order, plus
the diagnostics under the cursor, in a Markdown float above it that closes
on the next key unless that key is the hover key again."""

from __future__ import annotations

from pathlib import Path

from kelpye.interfaces.core_settings import PROVIDERS_ORDER
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces import HOVER_BUFFER, HOVER_TYPE
from kelpye_core_plugins.lang.interfaces.commands import lang_hover_close, lang_hover_show
from kelpye_core_plugins.lang.interfaces.requests import Doc, Hover, HoverDoc, Markup
from tests.unit.fakes.providers import Gated
from tests.unit.interfaces.harness import Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    diag,
    linter,
    notified,
    provider,
    refreshed,
    setup,
    shown_file,
)

TEXT = "def f(x):\n    return x\n"


def keyed(api: UserApi) -> None:
    """``setup`` with K on hover and C-f moving right, as a user's keys would."""
    setup(api)

    @command("t-right")
    def right(v: View) -> None:
        p = v.selections.main.head
        v.select(SelectionSet.cursor(Position(p.line, p.col + 1)))

    api.register_command(right)
    api.keymap.bind(KeyBind("K", lang_hover_show), KeyBind("C-f", right))
    api.in_scope(HOVER_TYPE).keymap.bind(KeyBind("q", lang_hover_close))  # what LangPlugin offers there


def says(text: str, markup: Markup = Markup.MARKDOWN) -> HoverDoc:
    return HoverDoc(Doc(text, markup))


def float_of(api: UserApi) -> View | None:
    return next((v for v in client(api).layout.floats() if v.buffer.name == HOVER_BUFFER), None)


def hover_text(api: UserApi) -> str:
    f = float_of(api)
    assert f is not None, "no hover float"
    return str(f.buffer.text)


async def hovering(api: UserApi, d: Driver | None = None) -> View:
    if d is not None:
        await d.press("K")
    else:
        await api.commands.run(lang_hover_show)
    await until(lambda: float_of(api) is not None)
    f = float_of(api)
    assert f is not None
    return f


@async_test
async def test_stacked_labelled_rank_order(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        slow = Gated(says("**second** doc"))
        provider(api, "first", {Hover: says("first doc")})
        provider(api, "second", {Hover: slow})
        api.values.set(PROVIDERS_ORDER, ("second", "first"))
        await hovering(api)
        await until(lambda: "first doc" in hover_text(api))
        slow.open()
        await until(lambda: "second" in hover_text(api))
        assert hover_text(api) == "[second]\n**second** doc\n\n[first]\nfirst doc"


@async_test
async def test_markdown_type(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Hover: says("f(x) -> int", Markup.PLAIN)})
        f = await hovering(api)
        assert f.buffer.name.endswith(".md") and f.buffer.read_only
        assert hover_text(api) == "[py]\n```text\nf(x) -> int\n```"  # plain text isn't read as Markdown


@async_test
async def test_includes_diagnostics_under_cursor(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0, 0, "unused f", source="ruff", code="F841"), diag(1, 4, "elsewhere"))
        p.changed()
        await refreshed(api, b)
        await hovering(api)
        assert hover_text(api) == "[lint] error: unused f (ruff F841)"
        assert v.selections.main.head == Position(0, 0)


@async_test
async def test_closes_on_move_key_cg(tmp_path: Path) -> None:
    async with core(keyed) as (api, d):
        assert d is not None
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Hover: says("doc")})
        origin = view(api)
        await hovering(api, d)
        await d.press("C-f")
        await until(lambda: float_of(api) is None)
        assert origin.selections.main.head == Position(0, 1)  # the key still moved
        await hovering(api, d)
        await d.press("C-g")
        await until(lambda: float_of(api) is None)


@async_test
async def test_k_again_focuses(tmp_path: Path) -> None:
    async with core(keyed) as (api, d):
        assert d is not None
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Hover: says("doc")})
        origin = view(api)
        f = await hovering(api, d)
        await d.press("K")
        assert view(api) is f and float_of(api) is f
        await d.press("q")
        await until(lambda: float_of(api) is None)
        assert view(api) is origin


@async_test
async def test_late_answer_appended(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        late = Gated(says("late doc"))
        provider(api, "fast", {Hover: says("fast doc")})
        provider(api, "slow", {Hover: late})
        api.values.set(PROVIDERS_ORDER, ("fast", "slow"))
        await hovering(api)
        assert hover_text(api) == "[fast]\nfast doc"
        late.open()
        await until(lambda: "late doc" in hover_text(api))
        assert hover_text(api) == "[fast]\nfast doc\n\n[slow]\nlate doc"


@async_test
async def test_no_answer_message(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        p = provider(api, "py", {Hover: None})
        await api.commands.run(lang_hover_show)
        await until(lambda: "No hover information found (asked py)" in notified(api))
        assert float_of(api) is None and len(p.asked) == 1
        assert (await api.commands.run(lang_hover_show, unattended=True))["why"] == "No hover information found (asked py)"


@async_test
async def test_unattended_returns_answers(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Hover: says("doc")}, label="Agent")
        assert await api.commands.run(lang_hover_show, unattended=True) == [{"provider": "py", "label": "Agent", "text": "doc"}]
        assert float_of(api) is None
