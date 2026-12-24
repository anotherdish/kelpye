"""``Keyboard.history`` and ``key-history`` (ui/keymap.py)."""

from __future__ import annotations

import pytest

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.keymap import MAX_KEY_HISTORY, Bound, KeyBind, Lost, parse_keys
from kelpye.interfaces.ui.view import AtCorner, Corner
from tests.unit.interfaces.harness import NORMAL, async_test, cmd, core, editing, register, register_types, view
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt


def setup(api: UserApi) -> None:
    register_types(api)
    editing(api)
    api.keymap.bind(KeyBind("x", register(api, lambda: None, "t-wide")))
    api.in_scope(NORMAL).keymap.bind(KeyBind("x", register(api, lambda: None, "t-normal")))


@async_test
async def test_a_record_keeps_what_the_view_was_and_what_lost() -> None:
    async with core(setup) as (api, d):
        kb, v = client(api).keyboard, view(api)
        v.enter(NORMAL)
        await d.press("x")
        v.leave(NORMAL)
        [r] = kb.history()
        assert r.keys == parse_keys("x") and r.view == v.id and NORMAL in r.path
        assert r.bound is not None and r.bound.command == "t-normal"
        found = kb.explain(r)
        assert not found.stale
        assert [(c.binding.command, c.lost) for c in found.candidates if isinstance(c.binding, Bound)] == [
            ("t-normal", None), ("t-wide", Lost.WIDER_SCOPE)]
        api.keymap.bind(KeyBind("y", cmd("t-wide")))
        assert kb.explain(r).stale


@async_test
async def test_key_history_opens_from_a_float() -> None:
    async with core(setup) as (api, d):
        v = client(api).layout.float(api.buffers.create("float"), AtCorner(Corner.TOP_RIGHT), max_width=10, max_height=5)
        assert "No keys yet" in await api.commands.run("key-history", view=v)


@async_test
async def test_history_is_bounded_oldest_first() -> None:
    async with core(setup) as (api, d):
        await d.press(" ".join(["y", *["x"] * MAX_KEY_HISTORY]))
        got = client(api).keyboard.history()
        assert len(got) == MAX_KEY_HISTORY and all(r.keys == parse_keys("x") for r in got)


@async_test
async def test_key_history_says_what_ran_and_what_it_shadowed() -> None:
    async with core(setup) as (api, d):
        view(api).enter(NORMAL)
        await d.press("x")
        body = await api.commands.run("key-history", view=view(api))
        assert "t-normal" in body and "shadowed: t-wide" in body and Lost.WIDER_SCOPE in body


@pytest.mark.security
@async_test
async def test_an_agent_sees_its_own_keys_but_never_the_users() -> None:
    async with core(setup) as (api, d):
        view(api).enter(NORMAL)
        await d.press("x")
        who = api.child("session-1", label="Agent", agent_session=True)
        kb = client(api).keyboard
        with who.acting():
            await kb.feed("x")
            users, own = kb.history()
            assert users.keys is None and users.bound is not None and users.bound.command == "t-normal"
            assert (users.bound.args, users.bound.path) == ((), ()) and NORMAL in users.path
            assert not kb.explain(users).candidates
            assert own.keys == parse_keys("x")
        assert [r.keys for r in kb.history()] == [parse_keys("x")] * 2


@pytest.mark.security
@async_test
async def test_the_key_history_buffer_never_holds_typed_text() -> None:
    async with core(setup) as (api, d):
        api.keymap.set_default(cmd("t-insert"))
        await d.press("j C-q")
        body = await api.commands.run("key-history", view=view(api))
        shown = api.buffers.named("*key-history*")
        assert shown is not None and str(shown.text) == body
        typed = next(line for line in body.splitlines() if "t-insert" in line)
        assert typed.split()[0] == "(text)" and "C-q" in body
        view(api).enter(NORMAL)
        api.keymap.set_default(None)
        await d.press("k")  # unbound: text typed in the wrong place
        body = await api.commands.run("key-history", view=view(api))
        assert body.splitlines()[2].split()[0] == "(text)"


@pytest.mark.security
@async_test
async def test_a_secret_prompts_keys_are_never_kept() -> None:
    async with core(setup) as (api, d):
        await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        await d.press("h u n t")
        client(api).prompt.cancel()
        assert not client(api).keyboard.history()
