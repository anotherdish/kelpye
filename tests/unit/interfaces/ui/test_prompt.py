"""Prompt (ui/prompt.py): asking for text, choices and confirmation, the
core-owned candidate state, and secret input.

Prompts are started by running an asking command in a task (``start_prompt``)
and answered with keys from the Driver, through the test ``editing`` Plugin
(printable keys insert, RET accepts, C-n / C-p move).
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import weakref

import pytest

from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces import core_settings
from kelpye.interfaces.runtime.command import CommandContext, Unattended, command
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    CommandInvoked,
    Event,
    KeyInput,
    KeyPending,
    PromptChanged,
    SelectionChanged,
)
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.client import TextInput
from kelpye.interfaces.ui.prompt import Candidate, Pick, PromptCancelled
from tests.unit.interfaces.harness import async_test, core, editing, logged
from tests.unit.interfaces.ui.ui_helpers import agent, asking, client, start_prompt, until

FRUIT = [Candidate("apple", 1), Candidate("apricot", 2), Candidate("banana", 3)]


def labels(api) -> list[str]:
    active = client(api).prompt.active
    assert active is not None
    return [c.label for c in active.candidates]


def selected(api) -> int | None:
    active = client(api).prompt.active
    assert active is not None
    return active.selected


async def finish(task: asyncio.Task):
    return await asyncio.wait_for(task, 5)


# --- read_text --------------------------------------------------------------------


@async_test
async def test_read_text_returns_the_typed_input():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        await d.type("bob")
        await d.press("RET")
        assert await finish(task) == "bob"


@async_test
async def test_read_text_starts_with_initial():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: ", initial="abc"))
        await d.type("d")
        client(api).prompt.accept()
        assert await finish(task) == "abcd", "typing goes on after it"


@async_test
async def test_active_describes_the_prompt():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        active = client(api).prompt.active
        assert active is not None
        assert (active.label, active.secret, list(active.candidates)) == ("Name: ", False, [])
        assert active.view.prompt is True
        client(api).prompt.accept()
        await finish(task)
        assert client(api).prompt.active is None


@async_test
async def test_prompt_view_is_active_while_prompting():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        active = client(api).prompt.active
        assert client(api).layout.active.id == active.view.id
        client(api).prompt.accept()
        await finish(task)


@async_test
async def test_the_prompt_view_lives_as_long_as_the_client():
    async with core(editing) as (api, _):
        first = await start_prompt(api, lambda ctx: ctx.prompt.read_text("1: "))
        view_id = client(api).prompt.active.view.id
        client(api).prompt.accept()
        await finish(first)
        assert api.view(view_id) is not None
        second = await start_prompt(api, lambda ctx: ctx.prompt.read_text("2: "))
        assert client(api).prompt.active.view.id == view_id
        client(api).prompt.accept()
        await finish(second)


@async_test
async def test_prompt_changed_on_open_and_close():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        view_id = client(api).prompt.active.view.id
        opened = len(logged(api, PromptChanged))
        client(api).prompt.accept()
        await finish(task)
        assert opened >= 1
        assert len(logged(api, PromptChanged)) > opened
        assert {r.event.view for r in logged(api, PromptChanged)} == {view_id}


# --- cancelling ---------------------------------------------------------------------


def cancellable(seen: list[str]):
    async def ask(ctx: CommandContext) -> str:
        try:
            return await ctx.prompt.read_text("Q: ")
        except PromptCancelled:
            seen.append("cancelled")
            raise

    return ask


@async_test
async def test_an_ask_replaces_a_prompt_focus_has_left_but_not_one_that_has_focus():
    async with core(editing) as (api, _):
        c = client(api)
        seen: list[str] = []
        first = await start_prompt(api, cancellable(seen))
        with pytest.raises(RuntimeError):
            await c.prompt.read_text("Nested: ")
        c.layout.focus(c.layout.recent_view())
        second = asyncio.create_task(api.commands.run(asking(api, lambda ctx: ctx.prompt.read_text("Second: "))))
        await until(lambda: c.prompt.active is not None and c.prompt.active.label == "Second: ")
        assert await finish(first) is None and seen == ["cancelled"]
        assert c.prompt.active is not None and c.layout.active is c.prompt.active.view
        c.prompt.accept()
        assert await finish(second) == ""


@async_test
async def test_cancel_raises_prompt_cancelled_in_the_caller():
    async with core(editing) as (api, _):
        seen: list[str] = []
        task = await start_prompt(api, cancellable(seen))
        client(api).prompt.cancel()
        assert await finish(task) is None
        assert seen == ["cancelled"]
        assert client(api).prompt.active is None


@async_test
async def test_c_g_cancels_the_prompt():
    async with core(editing) as (api, d):
        seen: list[str] = []
        task = await start_prompt(api, cancellable(seen))
        await d.press("C-g")
        assert await finish(task) is None
        assert seen == ["cancelled"]


@async_test
async def test_move_accept_cancel_without_a_prompt_do_nothing():
    async with core(editing) as (api, _):
        p = client(api).prompt
        p.move(1)
        p.accept()
        p.cancel()
        assert p.active is None


@async_test
async def test_second_prompt_on_one_client_raises():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("1: "))
        with pytest.raises(RuntimeError):
            await client(api).prompt.read_text("2: ")
        client(api).prompt.accept()
        await finish(task)


# --- choose / confirm ---------------------------------------------------------------


@async_test
async def test_choose_returns_the_selected_candidates_value():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        await d.type("ban")
        await d.press("RET")
        assert await finish(task) == 3


@async_test
async def test_default_ranking_is_exact_prefix_match():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        assert sorted(labels(api)) == ["apple", "apricot", "banana"]
        await d.type("ap")
        assert sorted(labels(api)) == ["apple", "apricot"]
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_candidates_are_capped_at_max_candidates():
    async with core(editing) as (api, _):
        api.values.set(core_settings.PROMPT_MAX_CANDIDATES, 2)
        many = [Candidate(f"c{i}", i) for i in range(5)]
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("C: ", many))
        assert len(labels(api)) == 2
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_selection_starts_at_zero_when_a_match_is_required():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        assert selected(api) == 0
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_selection_starts_empty_when_no_match_is_required():
    async with core(editing) as (api, _):
        task = await start_prompt(
            api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT, require_match=False)
        )
        assert selected(api) is None
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_selection_resets_when_the_input_changes():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        await d.press("C-n")
        assert selected(api) == 1
        await d.type("a")
        assert selected(api) == 0
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_move_wraps_around():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        await d.press("C-p")
        assert selected(api) == 2
        await d.press("C-n")
        assert selected(api) == 0
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_move_without_candidates_does_nothing():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", []))
        client(api).prompt.move(1)
        assert selected(api) is None
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_accept_without_a_selection_does_nothing_when_a_match_is_required():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT))
        await d.type("zzz")
        assert labels(api) == [] and selected(api) is None
        client(api).prompt.accept()
        assert client(api).prompt.active is not None
        assert not task.done()
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_choose_returns_raw_input_when_nothing_is_chosen_and_no_match_required():
    async with core(editing) as (api, d):
        task = await start_prompt(
            api, lambda ctx: ctx.prompt.choose("Fruit: ", FRUIT, require_match=False)
        )
        await d.type("kiwi")
        client(api).prompt.accept()
        assert await finish(task) == "kiwi"


@async_test
async def test_async_candidates_get_the_current_input():
    async with core(editing) as (api, d):
        seen: list[str] = []

        async def source(text: str):
            seen.append(text)
            return [Candidate(text + "!", text)]

        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Q: ", source))
        await d.type("x")
        await until(lambda: labels(api) == ["x!"])
        client(api).prompt.accept()
        assert await finish(task) == "x"
        assert "x" in seen


@async_test
async def test_async_candidates_call_is_cancelled_when_the_input_changes():
    async with core(editing) as (api, d):
        cancelled: list[str] = []

        async def source(text: str):
            if text == "a":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.append(text)
                    raise
            return [Candidate(text, text)]

        task = await start_prompt(api, lambda ctx: ctx.prompt.choose("Q: ", source))
        await d.type("a")
        await d.type("b")
        await until(lambda: cancelled == ["a"])
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_confirm_yes_is_true():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.confirm("Sure? "))
        assert labels(api) == ["yes", "no"]
        await d.press("RET")
        assert await finish(task) is True


@async_test
async def test_confirm_no_is_false():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.confirm("Sure? "))
        await d.type("n")
        await d.press("RET")
        assert await finish(task) is False


# --- unattended runs and Owner Labels ---------------------------------------------


@async_test
async def test_asking_in_an_unattended_run_raises():
    async with core(editing) as (api, _):

        @command("t-ask-unattended")
        async def ask(ctx: CommandContext) -> str:
            return await ctx.prompt.read_text("Q: ")

        api.register_command(ask)
        with pytest.raises(Unattended):
            await api.commands.run("t-ask-unattended", unattended=True)
        assert client(api).prompt.active is None


@async_test
async def test_labelled_actor_prompt_is_prefixed_with_its_label():
    async with core(editing) as (api, d):
        with agent(api).acting():
            task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        active = client(api).prompt.active
        assert active is not None and active.owner_label == "Agent"
        await d.type("x")
        assert d.echo().startswith("[Agent] Name: ")
        client(api).prompt.cancel()
        await finish(task)


# --- secret input -------------------------------------------------------------------


INPUT_EVENTS = (KeyInput, KeyPending, CommandInvoked, BufferChanged, SelectionChanged)


def events_since(api, n: int) -> list[Event]:
    return [r.event for r in api.events.recent(limit=10**6)][n:]


async def start_secret(api):
    task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
    return task, len(api.events.recent(limit=10**6))


@pytest.mark.security
@async_test
async def test_secret_prompt_returns_the_plaintext():
    async with core(editing) as (api, d):
        task, _ = await start_secret(api)
        assert client(api).prompt.active.secret is True
        await d.type("pw1")
        await d.press("RET")
        assert await finish(task) == "pw1"


@pytest.mark.security
@async_test
async def test_secret_prompt_buffer_reads_the_mask():
    async with core(editing) as (api, d):
        task, _ = await start_secret(api)
        await d.type("pw1é")
        assert str(client(api).prompt.active.view.buffer.text) == "****"
        client(api).prompt.cancel()
        await finish(task)


@pytest.mark.security
@async_test
async def test_secret_prompt_buffer_has_no_shared_text():
    """Neither the plaintext nor the mask reaches a Rust engine (a parser)."""
    async with core(editing) as (api, d):
        task, _ = await start_secret(api)
        await d.type("pw1")
        assert client(api).prompt.active.view.buffer.shared_text() is None
        client(api).prompt.cancel()
        await finish(task)


@pytest.mark.security
@async_test
async def test_secret_prompt_frame_shows_the_mask():
    async with core(editing) as (api, d):
        task, _ = await start_secret(api)
        await d.type("hunter2")
        assert "hunter2" not in d.echo()
        assert "*******" in d.echo()
        client(api).prompt.cancel()
        await finish(task)


@pytest.mark.security
@async_test
async def test_secret_prompt_publishes_only_prompt_changed_for_input():
    async with core(editing) as (api, d):
        task, n = await start_secret(api)
        await d.type("pw1")
        await d.press("C-n")  # runs a command from a key
        during = events_since(api, n)
        client(api).prompt.accept()
        await finish(task)
        assert [e for e in during if isinstance(e, INPUT_EVENTS)] == []
        assert all(isinstance(e, PromptChanged) for e in during)


@pytest.mark.security
@async_test
async def test_secret_prompt_text_input_is_not_logged():
    async with core(editing) as (api, d):
        task, n = await start_secret(api)
        await d.send(TextInput("hunter2"))
        await d.press("RET")
        assert await finish(task) == "hunter2"
        assert not any("hunter2" in repr(e) for e in events_since(api, n))


@pytest.mark.security
@async_test
async def test_secret_prompt_keeps_no_undo_history():
    async with core(editing) as (api, d):
        task, _ = await start_secret(api)
        await d.type("pw")
        assert client(api).prompt.active.view.buffer.undo() is False
        client(api).prompt.cancel()
        await finish(task)


@pytest.mark.security
@async_test
async def test_secret_prompt_is_not_profiled():
    async with core(editing) as (api, d):
        api.profile.start()
        task, _ = await start_secret(api)
        before = len(api.profile.turns(limit=10**9))
        await d.type("pw")
        await d.press("C-n")
        assert len(api.profile.turns(limit=10**9)) == before
        client(api).prompt.cancel()
        await finish(task)


# --- pick: actions, marks, selection ------------------------------------------------


def active(api):
    a = client(api).prompt.active
    assert a is not None
    return a


@async_test
async def test_pick_returns_the_selected_value_and_the_query():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("Fruit: ", FRUIT))
        await d.type("ban")
        await d.press("RET")
        assert await finish(task) == Pick((3,), None, "ban")


@async_test
async def test_accept_with_an_action_names_it_in_the_pick():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, actions=("split",)))
        client(api).prompt.move(1)
        client(api).prompt.accept("split")
        assert await finish(task) == Pick((2,), "split", "")


@async_test
async def test_accept_with_an_unknown_action_raises():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, actions=("split",)))
        with pytest.raises(ValueError):
            client(api).prompt.accept("kill")
        assert not task.done()
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_an_action_finishes_even_without_a_selection():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, actions=("export",)))
        await d.type("zzz")
        client(api).prompt.accept()
        assert not task.done()
        client(api).prompt.accept("export")
        assert await finish(task) == Pick((), "export", "zzz")


@async_test
async def test_marks_are_returned_in_mark_order():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, multi=True))
        p = client(api).prompt
        p.select(2)
        p.toggle_mark()
        p.select(0)
        p.toggle_mark()
        assert (active(api).marked, active(api).marks) == (frozenset({0, 2}), 2)
        p.accept()
        assert (await finish(task)).values == (3, 1)


@async_test
async def test_toggle_mark_twice_unmarks():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, multi=True))
        p = client(api).prompt
        p.toggle_mark()
        p.toggle_mark()
        assert active(api).marks == 0
        p.accept()
        assert (await finish(task)).values == (1,)


@async_test
async def test_toggle_mark_does_nothing_without_multi():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT))
        client(api).prompt.toggle_mark()
        assert active(api).marks == 0
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_marks_survive_filtering_and_count_hidden_ones():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, multi=True))
        client(api).prompt.select(-1)  # banana
        client(api).prompt.toggle_mark()
        await d.type("ap")
        a = active(api)
        assert (a.marked, a.marks) == (frozenset(), 1)
        client(api).prompt.accept()
        assert (await finish(task)).values == (3,)


@async_test
async def test_marked_without_multi_raises():
    async with core(editing) as (api, _):
        with pytest.raises(ValueError):
            await client(api).prompt.pick("F: ", FRUIT, marked=[1])


@async_test
async def test_marked_and_selected_restore_an_earlier_pick():
    async with core(editing) as (api, _):
        task = await start_prompt(
            api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, multi=True, marked=[3], selected=2)
        )
        a = active(api)
        assert (a.selected, a.marked) == (1, frozenset({2}))
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_select_counts_negative_from_the_end_and_clamps():
    async with core(editing) as (api, _):
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT))
        p = client(api).prompt
        p.select(-1)
        assert selected(api) == 2
        p.select(99)
        assert selected(api) == 2
        p.select(-99)
        assert selected(api) == 0
        p.cancel()
        await finish(task)


@async_test
async def test_filter_false_keeps_source_order_and_positions():
    async with core(editing) as (api, d):
        source = [Candidate("zeta", 1, positions=(0,)), Candidate("alpha", 2)]
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", source, filter=False))
        await d.type("q")
        assert list(active(api).candidates) == source
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_the_ranker_gets_the_limit_and_its_positions_are_shown():
    async with core(editing) as (api, d):
        seen: list[int] = []

        def rank(text, candidates, limit):
            seen.append(limit)
            return [dataclasses.replace(c, positions=(0,)) for c in candidates if text in c.label][:limit]

        api.values.set(core_settings.PROMPT_RANK, rank)
        api.values.set(core_settings.PROMPT_MAX_CANDIDATES, 2)
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", FRUIT, multi=True))
        await d.type("a")
        a = active(api)
        assert seen[-1] == 2
        assert [(c.label, c.positions) for c in a.candidates] == [("apple", (0,)), ("apricot", (0,))]
        client(api).prompt.select(1)
        client(api).prompt.toggle_mark()  # the mark is on the source candidate behind the copy
        await d.type("p")
        assert active(api).marked == frozenset({1})
        client(api).prompt.accept()
        assert (await finish(task)).values == (2,)


@async_test
async def test_a_newline_in_the_input_reads_as_a_space():
    async with core(editing) as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        buffer = active(api).view.buffer
        buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "a\nb")])  # e.g. a linewise paste
        client(api).prompt.accept()
        assert await finish(task) == "a b"


# --- streams --------------------------------------------------------------------------


@async_test
async def test_a_stream_is_ranked_as_it_arrives():
    async with core(editing) as (api, d):
        gate = asyncio.Event()

        async def stream():
            yield Candidate("apple", 1)
            await gate.wait()
            yield Candidate("apricot", 2)
            yield Candidate("banana", 3)

        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", stream()))
        await until(lambda: labels(api) == ["apple"])
        a = active(api)
        assert (a.loading, a.total, a.selected) == (True, 1, 0)
        await d.type("ap")
        gate.set()
        await until(lambda: not active(api).loading)
        assert labels(api) == ["apple", "apricot"]
        assert active(api).total == 3
        client(api).prompt.cancel()
        await finish(task)


@async_test
async def test_the_selection_stays_on_its_candidate_as_more_arrive():
    async with core(editing) as (api, _):
        gate = asyncio.Event()

        async def stream():
            yield Candidate("b", 2)
            yield Candidate("c", 3)
            await gate.wait()
            yield Candidate("a", 1)

        def rank(text, candidates, limit):
            return sorted(candidates, key=lambda c: c.label)[:limit]

        api.values.set(core_settings.PROMPT_RANK, rank)
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("F: ", stream()))
        await until(lambda: labels(api) == ["b", "c"])
        client(api).prompt.select(1)  # c
        gate.set()
        await until(lambda: labels(api) == ["a", "b", "c"])
        assert selected(api) == 2
        client(api).prompt.accept()
        assert (await finish(task)).values == (3,)


@async_test
async def test_a_function_stream_is_rerun_and_the_old_one_closed_on_input_change():
    async with core(editing) as (api, d):
        closed: list[str] = []

        def source(text: str):
            async def run():
                try:
                    yield Candidate(text + "1", text)
                    await asyncio.Event().wait()
                finally:
                    closed.append(text)

            return run()

        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("Q: ", source, filter=False))
        await until(lambda: labels(api) == ["1"])
        await d.type("x")
        await until(lambda: labels(api) == ["x1"])
        await until(lambda: closed == [""])
        client(api).prompt.cancel()
        await finish(task)
        await until(lambda: closed == ["", "x"])


@async_test
async def test_a_mark_carries_over_to_an_equal_candidate_from_a_rerun():
    async with core(editing) as (api, d):
        async def source(text: str):
            return [Candidate("same", "v"), Candidate(text or "other", text)]

        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("Q: ", source, multi=True, filter=False))
        await until(lambda: labels(api) == ["same", "other"])
        client(api).prompt.toggle_mark()
        await d.type("x")
        await until(lambda: labels(api) == ["same", "x"])
        assert (active(api).marked, active(api).marks) == (frozenset({0}), 1)
        client(api).prompt.accept()
        assert (await finish(task)).values == ("v",)


# --- the prompt's Key State -------------------------------------------------------------


@async_test
async def test_prompt_view_takes_the_initial_state_at_prompt_while_active():
    async with core(editing) as (api, _):
        api.values.set(core_settings.INITIAL_KEY_STATE, KeyState("normal"))
        api.in_scope(PROMPT).values.set(core_settings.INITIAL_KEY_STATE, KeyState("insert"))
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        view = active(api).view
        assert view.key_state == KeyState("insert") and view.buffer.type == PROMPT
        client(api).prompt.accept()
        await finish(task)
        assert view.key_state is None


@async_test
async def test_prompt_key_state_defaults_to_none_whatever_user_sets():
    async with core(editing) as (api, _):
        api.values.set(core_settings.INITIAL_KEY_STATE, KeyState("normal"))
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Q: "))
        assert active(api).view.key_state is None
        client(api).prompt.cancel()
        await finish(task)


def test_initial_key_state_takes_only_a_key_state_value():
    with pytest.raises(ValueError):
        core_settings.INITIAL_KEY_STATE.validate("insert")  # type: ignore[misc]


class Thing:
    """A candidate's value whose release can be seen."""


@pytest.mark.parametrize("accept", [True, False], ids=["accepted", "cancelled"])
@async_test
async def test_a_finished_pick_lets_go_of_what_wasnt_picked_without_a_collection(accept: bool):
    async with core(editing) as (api, _):
        things = [Thing() for _ in range(3)]
        refs = [weakref.ref(t) for t in things]
        offered = [Candidate(f"thing {i}", t) for i, t in enumerate(things)]
        del things

        async def source():
            while offered:
                yield offered.pop(0)

        gc.disable()  # cycles that outlive the prompt must not hold its candidates
        try:
            task = await start_prompt(api, lambda ctx: ctx.prompt.pick("Q: ", source(), multi=True))
            await until(lambda: len(labels(api)) == 3)
            prompt = client(api).prompt
            prompt.toggle_mark()
            if accept:
                prompt.accept()
                pick = await finish(task)
                assert [v is refs[0]() for v in pick.values] == [True]
            else:
                prompt.cancel()
                await finish(task)
            await until(lambda: [r() is not None for r in refs] == [accept, False, False])
        finally:
            gc.enable()
