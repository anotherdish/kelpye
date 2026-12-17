"""Contract tests for ``Buffer`` (text/buffer.py): edits, Edit Groups, undo,
versions and read-only ownership, through a core started with
``start_core(init=...)``.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable

import pytest

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.events import BufferChanged
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, ReadOnlyError
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from tests.unit.interfaces.harness import async_test, core, edit, logged, register, view

ORIGIN = Position(0, 0)


def text(b: Buffer) -> str:
    return str(b.text)


def changes(api: PluginApi, b: Buffer) -> int:
    return len([r for r in logged(api, BufferChanged) if r.event.buffer == b.id])


async def within(api: PluginApi, fn: Callable[[], object]) -> None:
    """Run ``fn`` as a command, so its Events have been delivered on return."""
    name = f"t-within-{next(_ids)}"
    register(api, fn, name)
    await api.commands.run(name)


_ids = itertools.count()


# --- apply ----------------------------------------------------------------------


@async_test
async def test_apply_changes_text_and_increases_version() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b", text="hello")
        v = b.version
        edit(b, Position(0, 5), " world")
        assert text(b) == "hello world"
        assert b.version > v


@async_test
async def test_shared_text_follows_every_edit() -> None:
    """What a Rust engine follows: the Buffer's latest revision, through edits, undo and sync alike."""
    async with core() as (api, _):
        b = api.buffers.create("b", text="hello")
        shared = b.shared_text()
        assert shared is not None
        start = shared.revision
        edit(b, Position(0, 5), " world")
        assert shared.revision == start + 1
        assert b.undo()
        assert shared.revision == start + 2
        b.apply([])
        assert shared.revision == start + 2


@async_test
async def test_invalid_batch_raises_and_changes_nothing() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b", text="abcdef")
        v = b.version
        overlapping = [
            TextEdit(Range(Position(0, 0), Position(0, 3)), "x"),
            TextEdit(Range(Position(0, 2), Position(0, 4)), "y"),
        ]
        with pytest.raises(ValueError):
            b.apply(overlapping)
        assert text(b) == "abcdef"
        assert b.version == v


@async_test
async def test_apply_moves_selections_of_views_showing_the_buffer() -> None:
    async with core() as (api, _):
        v = view(api)
        edit(v.buffer, ORIGIN, "hello")
        v.select(SelectionSet.cursor(Position(0, 3)))
        edit(v.buffer, ORIGIN, "ab")
        assert v.selections.main.head == Position(0, 5)


@async_test
async def test_text_snapshot_is_unchanged_by_later_edits() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b", text="one")
        snap = b.text
        edit(b, ORIGIN, "zero ")
        assert str(snap) == "one"
        assert text(b) == "zero one"


@async_test
async def test_edits_since_returns_later_batches_in_order() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        v = b.version
        first = [TextEdit(Range(ORIGIN, ORIGIN), "a")]
        second = [TextEdit(Range(Position(0, 1), Position(0, 1)), "b")]
        b.apply(first)
        b.apply(second)
        assert [list(batch) for batch in b.edits_since(v) or []] == [first, second]
        assert list(b.edits_since(b.version) or []) == []


# --- Edit Groups ------------------------------------------------------------------


@async_test
async def test_nested_groups_commit_once_as_one_undo_step() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")

        def nested() -> None:
            with b.group():
                edit(b, ORIGIN, "a")
                with b.group():
                    edit(b, ORIGIN, "b")
                edit(b, ORIGIN, "c")

        await within(api, nested)
        assert changes(api, b) == 1
        assert b.undo()
        assert text(b) == ""


@async_test
async def test_group_exited_by_exception_keeps_its_edits() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        with pytest.raises(RuntimeError):
            with b.group():
                edit(b, ORIGIN, "a")
                edit(b, ORIGIN, "b")
                raise RuntimeError
        assert text(b) == "ba"
        assert b.undo()
        assert text(b) == ""


@async_test
async def test_apply_from_another_task_commits_the_open_group() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")

        async def other() -> None:
            edit(b, ORIGIN, "B")

        with b.group():
            edit(b, ORIGIN, "A")
            await asyncio.create_task(other())
        assert text(b) == "BA"
        assert b.undo()
        assert text(b) == "A"
        assert b.undo()
        assert text(b) == ""


# --- undo and redo -----------------------------------------------------------------


@async_test
async def test_undo_and_redo_step_through_history() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        assert b.undo() is False
        edit(b, ORIGIN, "a")
        edit(b, Position(0, 1), "b")
        assert b.undo() and text(b) == "a"
        assert b.redo() and text(b) == "ab"
        assert b.redo() is False


@async_test
async def test_new_edit_after_undo_discards_redo() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        edit(b, ORIGIN, "a")
        b.undo()
        edit(b, ORIGIN, "z")
        assert b.redo() is False
        assert text(b) == "z"


@async_test
async def test_version_never_decreases_through_undo_and_redo() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        versions = [b.version]
        edit(b, ORIGIN, "a")
        versions.append(b.version)
        b.undo()
        versions.append(b.version)
        b.redo()
        versions.append(b.version)
        assert versions == sorted(set(versions))


@async_test
async def test_undo_publishes_buffer_changed() -> None:
    async with core() as (api, _):
        b = api.buffers.create("b")
        await within(api, lambda: edit(b, ORIGIN, "a"))
        before = changes(api, b)
        await within(api, b.undo)
        assert changes(api, b) == before + 1


@async_test
async def test_undo_restores_selections_in_the_calling_commands_view() -> None:
    async with core() as (api, _):

        def type_hello(ctx: CommandContext) -> None:
            edit(ctx.view.buffer, ORIGIN, "hello")
            ctx.view.select(SelectionSet.cursor(Position(0, 5)))

        def undo(ctx: CommandContext) -> None:
            ctx.view.buffer.undo()

        register(api, type_hello, "t-hello")
        register(api, undo, "t-undo")
        v = view(api)
        v.select(SelectionSet.cursor(ORIGIN))
        await api.commands.run("t-hello")
        assert v.selections.main.head == Position(0, 5)
        await api.commands.run("t-undo")
        assert text(v.buffer) == ""
        assert v.selections == SelectionSet.cursor(ORIGIN)


# --- read-only and the owner ---------------------------------------------------------


@pytest.mark.security
@async_test
async def test_read_only_refuses_others_and_names_the_owner() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*", text="x", read_only=True)
        assert b.owner == "user:gen"
        with pytest.raises(ReadOnlyError) as err:
            edit(b, ORIGIN, "y")
        assert err.value.owner == "user:gen"
        assert str(err.value) == f"{b.name} is read-only (written by user:gen)"
        assert text(b) == "x"


@pytest.mark.security
@async_test
async def test_read_only_refuses_undo_and_redo_by_others() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*")
        edit(b, ORIGIN, "a")
        b.undo()
        b.set_read_only(True)
        with pytest.raises(ReadOnlyError):
            b.redo()
        edit_undone = text(b)
        assert edit_undone == ""
        b.set_read_only(False)
        edit(b, ORIGIN, "a")
        b.set_read_only(True)
        with pytest.raises(ReadOnlyError):
            b.undo()
        assert text(b) == "a"


@async_test
async def test_owner_changes_read_only_buffer_without_undo_steps() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*", read_only=True)
            v = b.version
            edit(b, ORIGIN, "fresh")
        assert text(b) == "fresh"
        assert b.version > v
        assert b.undo() is False


@async_test
async def test_owner_change_drops_undo_history() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*")
        edit(b, ORIGIN, "user ")
        with gen.acting():
            edit(b, ORIGIN, "gen ")
        assert b.undo() is False
        assert text(b) == "gen user "


@async_test
async def test_user_unlocks_a_generated_buffer_to_edit_it() -> None:
    async with core() as (api, _):
        gen = api.child("gen")
        with gen.acting():
            b = api.buffers.create("*gen*", text="x", read_only=True)
        b.set_read_only(False)
        assert not b.read_only
        edit(b, ORIGIN, "y")
        assert text(b) == "yx"


@async_test
async def test_labelled_actor_may_unlock_its_own_buffer() -> None:
    async with core() as (api, _):
        agent = api.child("agent", label="Agent")
        with agent.acting():
            b = api.buffers.create("*agent*", read_only=True)
            b.set_read_only(False)
        assert not b.read_only


# --- undo holds and travel ------------------------------------------------------


async def _in_view(api: PluginApi, fn: Callable[[CommandContext], object]) -> None:
    name = f"t-in-view-{next(_ids)}"

    def run(ctx: CommandContext) -> None:
        fn(ctx)

    register(api, run, name)
    await api.commands.run(name)


@async_test
async def test_hold_joins_runs_into_one_undo_step() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        holds = []
        await _in_view(api, lambda ctx: holds.append(ctx.view.buffer.hold(ctx.view)))
        for ch in "abc":
            await _in_view(api, lambda ctx, ch=ch: edit(ctx.view.buffer, ctx.view.selections.main.head, ch))
        holds[0].close()
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "x"))
        assert text(b) == "xabc"
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == "abc"
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == ""
        await _in_view(api, lambda ctx: ctx.view.buffer.redo())
        assert text(b) == "abc"


@async_test
async def test_hold_publishes_buffer_changed_per_group() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        await _in_view(api, lambda ctx: ctx.view.buffer.hold(ctx.view))
        before = changes(api, b)
        for ch in "ab":
            await _in_view(api, lambda ctx, ch=ch: edit(ctx.view.buffer, ORIGIN, ch))
        assert changes(api, b) == before + 2


@async_test
async def test_another_actor_splits_a_hold() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        agent = api.child("agent", label="Agent")
        await _in_view(api, lambda ctx: ctx.view.buffer.hold(ctx.view))
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "a"))
        with agent.acting():
            await _in_view(api, lambda ctx: edit(ctx.view.buffer, Position(0, 1), "Z"))
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "b"))
        assert text(b) == "baZ"
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == "aZ"
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == "a"


@async_test
async def test_split_starts_a_new_step() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        holds = []
        await _in_view(api, lambda ctx: holds.append(ctx.view.buffer.hold(ctx.view)))
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "a"))
        holds[0].split()
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, Position(0, 1), "b"))
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == "a"
        assert not holds[0].active  # undo ends the hold


@async_test
async def test_retract_takes_back_the_newest_group_without_a_redo_branch() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        holds = []
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "x"))
        await _in_view(api, lambda ctx: holds.append(ctx.view.buffer.hold(ctx.view)))
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, Position(0, 1), "j"))
        results = []
        await _in_view(api, lambda ctx: results.append(holds[0].retract()))
        assert results == [True] and text(b) == "x"
        await _in_view(api, lambda ctx: results.append(holds[0].retract()))
        assert results == [True, False]  # the tip is no longer this hold's
        await _in_view(api, lambda ctx: ctx.view.buffer.redo())
        assert text(b) == "x"
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        assert text(b) == ""


@async_test
async def test_travel_walks_states_across_branches() -> None:
    async with core() as (api, _):
        b = view(api).buffer
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "one"))
        await _in_view(api, lambda ctx: ctx.view.buffer.undo())
        await _in_view(api, lambda ctx: edit(ctx.view.buffer, ORIGIN, "two"))
        await _in_view(api, lambda ctx: ctx.view.buffer.travel(-1))
        assert text(b) == "one"
        await _in_view(api, lambda ctx: ctx.view.buffer.travel(-1))
        assert text(b) == ""
        await _in_view(api, lambda ctx: ctx.view.buffer.travel(2))
        assert text(b) == "two"
