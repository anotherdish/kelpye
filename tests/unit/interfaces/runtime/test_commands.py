"""Contract tests for ``Commands`` and ``CommandContext`` (runtime/command.py),
driven through a core started with ``start_core(init=...)``.
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, ClassVar

import pytest

from kelpye.interfaces.runtime.command import (
    Ask,
    CommandContext,
    NoClient,
    PendingArg,
    RootArg,
    Unattended,
    command,
)
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    CommandCompleted,
    CommandFailed,
    CommandInvoked,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.prompt import PromptCancelled
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import async_test, cmd, core, edit, editing, logged, register, view
from kelpye.interfaces.ui.keymap import KeyState

NORMAL = KeyState("normal")

ORIGIN = Position(0, 0)


async def until(pred: Callable[[], bool]) -> None:
    """Yield to the core until ``pred()`` holds (the test timeout bounds it)."""
    while not pred():
        await asyncio.sleep(0)


def text(b: Buffer) -> str:
    return str(b.text)


# --- lookup and arguments ------------------------------------------------------


@async_test
async def test_run_unknown_name_raises_keyerror() -> None:
    async with core() as (api, _):
        with pytest.raises(KeyError):
            await api.commands.run("no-such-command")


@async_test
async def test_get_and_all_list_registered_command() -> None:
    async with core() as (api, _):
        name = register(api, lambda: None, "t-noop").name
        spec = api.commands.get(name)
        assert spec is not None and spec.name == "t-noop"
        assert any(s.name == "t-noop" for s in api.commands.all())
        assert api.commands.get("no-such-command") is None


@async_test
async def test_run_returns_the_functions_result() -> None:
    async with core() as (api, _):
        register(api, lambda: 42, "t-answer")
        assert await api.commands.run("t-answer") == 42


@async_test
async def test_explicit_args_then_defaults() -> None:
    async with core() as (api, _):

        def add(a: int, b: int = 10) -> int:
            return a + b

        register(api, add, "t-add")
        assert await api.commands.run("t-add", a=1) == 11
        assert await api.commands.run("t-add", a=1, b=2) == 3


@async_test
async def test_missing_required_argument_raises_typeerror() -> None:
    async with core() as (api, _):

        def need(a: int) -> int:
            return a

        register(api, need, "t-need")
        with pytest.raises(TypeError):
            await api.commands.run("t-need")


@async_test
async def test_injects_context_view_and_buffer() -> None:
    async with core() as (api, _):
        seen: dict[str, Any] = {}

        def inject(ctx: CommandContext, v: View, b: Buffer) -> None:
            seen.update(ctx=ctx, view=v, buffer=b)

        register(api, inject, "t-inject")
        await api.commands.run("t-inject")
        active = view(api)
        assert seen["view"].id == active.id
        assert seen["ctx"].view.id == active.id
        assert seen["buffer"].id == active.buffer.id


@async_test
async def test_explicit_argument_for_injected_parameter_raises_typeerror() -> None:
    async with core() as (api, _):

        def inject(buffer: Buffer) -> None:
            pass

        register(api, inject, "t-inject")
        other = api.buffers.create("other")
        with pytest.raises(TypeError):
            await api.commands.run("t-inject", buffer=other)


@async_test
async def test_code_run_has_no_key() -> None:
    async with core() as (api, _):
        keys: list[Any] = []

        def key(ctx: CommandContext) -> None:
            keys.append(ctx.key)

        register(api, key, "t-key")
        await api.commands.run("t-key")
        assert keys == [None]


# --- where it runs ------------------------------------------------------------


@async_test
async def test_view_targets_another_view() -> None:
    async with core() as (api, _):
        first = view(api)
        second = api.active_client().layout.split(first, focus=False)  # type: ignore[union-attr]
        seen: list[str] = []

        def where(v: View) -> None:
            seen.append(v.id)

        register(api, where, "t-where")
        await api.commands.run("t-where", view=second)
        await api.commands.run("t-where")
        assert seen == [second.id, first.id]


@async_test
async def test_closed_view_raises_valueerror() -> None:
    async with core() as (api, _):
        layout = api.active_client().layout  # type: ignore[union-attr]
        second = layout.split(view(api), focus=False)
        layout.close(second)

        def on_view(v: View) -> None:
            pass

        register(api, on_view, "t-view")
        with pytest.raises(ValueError):
            await api.commands.run("t-view", view=second)


@async_test
async def test_ctx_view_is_fixed_for_the_run() -> None:
    async with core() as (api, _):
        seen: list[str] = []

        def refocus(ctx: CommandContext) -> None:
            before = ctx.view.id
            other = ctx.layout.split(ctx.view, focus=False)
            ctx.layout.focus(other)
            seen.extend([before, ctx.view.id, ctx.layout.active.id])

        register(api, refocus, "t-refocus")
        await api.commands.run("t-refocus")
        assert seen[0] == seen[1]
        assert seen[2] != seen[0]


@async_test
async def test_without_client_only_client_commands_raise_noclient() -> None:
    async with core(attach=False) as (api, _):

        def plain() -> str:
            return "ok"

        def needs_buffer(b: Buffer) -> None:
            pass

        def with_ctx(ctx: CommandContext) -> bool:
            with pytest.raises(NoClient):
                _ = ctx.view
            with pytest.raises(NoClient):
                ctx.notify("hi")
            return ctx.has_client

        register(api, plain, "t-plain")
        register(api, needs_buffer, "t-needs-buffer")
        register(api, with_ctx, "t-with-ctx")
        assert await api.commands.run("t-plain") == "ok"
        assert await api.commands.run("t-with-ctx") is False
        with pytest.raises(NoClient):
            await api.commands.run("t-needs-buffer")


# --- events and results -------------------------------------------------------


@async_test
async def test_invoked_then_completed_with_one_invocation() -> None:
    async with core() as (api, _):
        register(api, lambda x: x, "t-echo")  # type: ignore[arg-type]
        await api.commands.run("t-echo", x=1)
        invoked = [r for r in logged(api, CommandInvoked) if r.event.command == "t-echo"]
        completed = [r for r in logged(api, CommandCompleted) if r.event.command == "t-echo"]
        assert len(invoked) == len(completed) == 1
        assert invoked[0].id < completed[0].id
        assert invoked[0].event.invocation == invoked[0].id
        assert completed[0].event.invocation == invoked[0].id
        assert dict(invoked[0].event.args) == {"x": 1}


@async_test
async def test_failure_publishes_failed_and_reraises() -> None:
    async with core() as (api, _):

        def boom() -> None:
            raise RuntimeError("boom")

        register(api, boom, "t-boom")
        with pytest.raises(RuntimeError, match="boom"):
            await api.commands.run("t-boom")
        failed = [r.event for r in logged(api, CommandFailed) if r.event.command == "t-boom"]
        assert len(failed) == 1 and not failed[0].cancelled
        assert not [r for r in logged(api, CommandCompleted) if r.event.command == "t-boom"]


@async_test
async def test_prompt_cancelled_returns_none_and_publishes_cancelled() -> None:
    async with core() as (api, _):

        def cancelled() -> str:
            raise PromptCancelled()

        register(api, cancelled, "t-cancelled")
        assert await api.commands.run("t-cancelled") is None
        failed = [r.event for r in logged(api, CommandFailed) if r.event.command == "t-cancelled"]
        assert len(failed) == 1 and failed[0].cancelled


@async_test
async def test_nested_run_is_caused_by_outer_run() -> None:
    async with core() as (api, _):
        register(api, lambda: None, "t-inner")

        async def outer() -> None:
            await api.commands.run("t-inner")

        register(api, outer, "t-outer")
        await api.commands.run("t-outer")
        by_name = {r.event.command: r for r in logged(api, CommandInvoked)}
        assert by_name["t-inner"].cause == by_name["t-outer"].id


@async_test
async def test_returns_after_sync_callbacks_ran() -> None:
    async with core() as (api, _):
        delivered: list[str] = []
        api.subscribe(CommandCompleted, lambda rec: delivered.append(rec.event.command))
        register(api, lambda: None, "t-noop")
        await api.commands.run("t-noop")
        assert "t-noop" in delivered


# --- Edit Groups ----------------------------------------------------------------


@async_test
async def test_one_edit_group_per_buffer_per_run() -> None:
    async with core() as (api, _):

        def three(b: Buffer) -> None:
            for ch in "abc":
                edit(b, ORIGIN, ch)

        register(api, three, "t-three")
        b = view(api).buffer
        before = len(logged(api, BufferChanged))
        await api.commands.run("t-three")
        assert text(b) == "cba"
        assert len(logged(api, BufferChanged)) == before + 1
        assert b.undo()
        assert text(b) == ""


@async_test
async def test_nested_run_joins_the_outer_group() -> None:
    async with core() as (api, _):

        def insert(b: Buffer, s: str) -> None:
            edit(b, ORIGIN, s)

        async def twice() -> None:
            await api.commands.run("t-insert-s", s="a")
            await api.commands.run("t-insert-s", s="b")

        register(api, insert, "t-insert-s")
        register(api, twice, "t-twice")
        b = view(api).buffer
        await api.commands.run("t-twice")
        assert text(b) == "ba"
        assert b.undo()
        assert text(b) == ""


@async_test
async def test_edits_before_a_failure_are_kept_as_one_group() -> None:
    async with core() as (api, _):

        def partial(b: Buffer) -> None:
            edit(b, ORIGIN, "a")
            edit(b, ORIGIN, "b")
            raise RuntimeError("late")

        register(api, partial, "t-partial")
        b = view(api).buffer
        with pytest.raises(RuntimeError):
            await api.commands.run("t-partial")
        assert text(b) == "ba"
        assert b.undo()
        assert text(b) == ""


# --- who runs it ----------------------------------------------------------------


class Owning(Plugin):
    """Registers a command that creates a read-only Buffer, and one that
    rewrites it.
    """

    name: ClassVar[str] = "owning"

    def activate(self, api: PluginApi) -> None:
        state: dict[str, Buffer] = {}

        def make() -> str:
            state["b"] = api.buffers.create("*owning*", read_only=True)
            return state["b"].owner or ""

        def refresh() -> None:
            edit(state["b"], ORIGIN, "fresh")

        register(api, make, "owning-make")
        owning_refresh = register(api, refresh, "owning-refresh")
        api.keymap.bind(KeyBind("C-c r", owning_refresh))


@async_test
async def test_function_runs_as_registering_plugin() -> None:
    async with core(lambda api: api.enable(Owning)) as (api, _):
        assert await api.commands.run("owning-make") == "owning"


@async_test
async def test_key_run_may_write_the_registering_plugins_read_only_buffer() -> None:
    async with core(lambda api: api.enable(Owning)) as (api, d):
        assert d is not None
        await api.commands.run("owning-make")
        await d.press("C-c r")
        (b,) = [x for x in api.buffers.all() if x.name == "*owning*"]
        assert text(b) == "fresh"
        assert not [r for r in logged(api, CommandFailed) if r.event.command == "owning-refresh"]


@async_test
async def test_key_press_run_has_source_user_and_the_key() -> None:
    def setup(api: UserApi) -> None:
        def key(ctx: CommandContext) -> None:
            keys.append(ctx.key)

        t_key = register(api, key, "t-key")
        api.keymap.bind(KeyBind("C-c k", t_key))

    keys: list[Any] = []
    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-c k")
        assert len(keys) == 1 and keys[0] is not None and keys[0].chord.key == "k"
        (rec,) = [r for r in logged(api, CommandInvoked) if r.event.command == "t-key"]
        assert rec.source == "user"


@async_test
async def test_pending_arguments_and_previous_command_from_keys() -> None:
    seen: list[tuple[dict[str, Any], str | None]] = []

    def setup(api: UserApi) -> None:
        def universal(ctx: CommandContext) -> None:
            ctx.keyboard.pend(count=4)

        def look(ctx: CommandContext) -> None:
            seen.append((dict(ctx.pending), ctx.previous_command))

        t_universal = register(api, universal, "t-universal")
        t_look = register(api, look, "t-look")
        api.keymap.bind(KeyBind("C-c u", t_universal))
        api.keymap.bind(KeyBind("C-c l", t_look))

    async with core(setup) as (_, d):
        assert d is not None
        await d.press("C-c u C-c l C-c l")
        assert seen == [({"count": 4}, "t-universal"), ({}, "t-look")]


@async_test
async def test_pending_arg_fills_a_parameter_and_explicit_args_win() -> None:
    got: list[tuple[int, str | None]] = []

    def setup(api: UserApi) -> None:
        def pend(ctx: CommandContext) -> None:
            ctx.keyboard.pend(count=3, register="a")

        def take(count: Annotated[int, PendingArg()] = 1,
                 reg: Annotated[str | None, PendingArg("register")] = None) -> None:
            got.append((count, reg))

        t_pend = register(api, pend, "t-pend")
        t_take = register(api, take, "t-take")
        api.keymap.bind(KeyBind("C-c p", t_pend))
        api.keymap.bind(KeyBind("C-c t", t_take))
        api.keymap.bind(KeyBind("C-c f", cmd("t-take", count=9)))

    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-c p C-c t C-c t C-c p C-c f")
        assert got == [(3, "a"), (1, None), (9, "a")]
        invoked = [r.event for r in logged(api, CommandInvoked) if r.event.command == "t-take"]
        assert dict(invoked[0].args) == {"count": 3, "reg": "a"}
        assert dict(invoked[2].args) == {"count": 9, "reg": "a"}


@async_test
async def test_pending_args_are_not_taken_by_runs_from_code() -> None:
    got: list[int] = []

    def setup(api: UserApi) -> None:
        def take(count: Annotated[int, PendingArg()] = 1) -> None:
            got.append(count)

        t_take = register(api, take, "t-take")
        api.keymap.bind(KeyBind("C-c t", t_take))

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        client.keyboard.pend(count=5)
        await api.commands.run("t-take")
        await d.press("C-c t")
        assert got == [1, 5]


@async_test
async def test_a_pending_value_of_the_wrong_type_is_ignored() -> None:
    got: list[int] = []

    def setup(api: UserApi) -> None:
        def take(count: Annotated[int, PendingArg()] = 1) -> None:
            got.append(count)

        t_take = register(api, take, "t-take")
        api.keymap.bind(KeyBind("C-c t", t_take))

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        client.keyboard.pend(count="3")
        await d.press("C-c t")
        client.keyboard.pend(count=True)
        await d.press("C-c t")
        assert got == [1, 1]


@pytest.mark.parametrize("hint", [list[int], float, "int | str"])
def test_pending_arg_on_a_non_scalar_parameter_is_refused(hint: Any) -> None:
    async def go() -> None:
        async with core(attach=False) as (api, _):
            def bad(x: Annotated[hint, PendingArg()]) -> None:  # type: ignore[valid-type]
                pass

            with pytest.raises(ValueError):
                register(api, bad, "t-bad")

    from tests.unit.interfaces.harness import run
    run(go())


@async_test
async def test_pending_arg_with_ask_asks_only_when_nothing_is_pending() -> None:
    got: list[int] = []

    def setup(api: UserApi) -> None:
        editing(api)

        def pend(ctx: CommandContext) -> None:
            ctx.keyboard.pend(count=7)

        def take(n: Annotated[int, PendingArg("count"), Ask("Count: ")]) -> None:
            got.append(n)

        t_pend = register(api, pend, "t-pend")
        t_take = register(api, take, "t-take")
        api.keymap.bind(KeyBind("C-c p", t_pend))
        api.keymap.bind(KeyBind("C-c t", t_take))

    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-c p C-c t")
        assert got == [7]
        await d.press("C-c t")
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        await d.type("2")
        await d.press("RET")
        await until(lambda: got == [7, 2])


@async_test
async def test_ctx_keys_text_and_binding_provenance() -> None:
    seen: list[tuple[Any, Any]] = []

    def setup(api: UserApi) -> None:
        def look(ctx: CommandContext, mode: str = "") -> None:
            seen.append((ctx.keys, ctx.text))

        t_look = register(api, look, "t-look")
        api.keymap.bind(KeyBind("C-c l", cmd("t-look", mode="x")))
        api.state_keymap(NORMAL).bind(KeyBind("l", t_look))

    async with core(setup) as (api, d):
        assert d is not None
        from kelpye.interfaces.ui.keymap import parse_keys

        await d.press("C-c l")
        view(api).set_key_state(NORMAL)
        await d.press("l")
        assert seen == [(parse_keys("C-c l"), "l"), (parse_keys("l"), "l")]
        first, second = [r.event for r in logged(api, CommandInvoked) if r.event.command == "t-look"]
        assert first.keys == parse_keys("C-c l") and first.binding is not None
        assert (first.binding.owner, first.binding.state, first.binding.via) == ("user", None, "keymap")
        assert first.binding.args == (("mode", "x"),)
        assert second.binding is not None and second.binding.state == NORMAL

@async_test
async def test_source_is_the_acting_child() -> None:
    async with core() as (api, _):
        register(api, lambda: None, "t-noop")
        agent = api.child("helper")
        with agent.acting():
            await api.commands.run("t-noop")
        (rec,) = [r for r in logged(api, CommandInvoked) if r.event.command == "t-noop"]
        assert rec.source == "user:helper"


# --- Ask ----------------------------------------------------------------------


@async_test
async def test_ask_str_reads_text_with_its_label() -> None:
    def setup(api: UserApi) -> None:
        editing(api)

        def greet(name: Annotated[str, Ask("Name: ")]) -> str:
            return f"hi {name}"

        register(api, greet, "t-greet")

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        task = asyncio.create_task(api.commands.run("t-greet"))
        await until(lambda: client.prompt.active is not None)
        assert client.prompt.active.label == "Name: "  # type: ignore[union-attr]
        await d.type("bo")
        await d.press("RET")
        assert await task == "hi bo"


@async_test
async def test_ask_not_asked_when_argument_given() -> None:
    async with core() as (api, _):

        def greet(name: Annotated[str, Ask("Name: ")]) -> str:
            return name

        register(api, greet, "t-greet")
        client = api.active_client()
        assert client is not None
        assert await api.commands.run("t-greet", name="x") == "x"
        assert client.prompt.active is None


@async_test
async def test_ask_using_is_awaited_with_ctx_and_label_after_middleware() -> None:
    order: list[str] = []

    async def ask(ctx: CommandContext, label: str) -> int:
        order.append(f"using:{label}")
        return 7

    def setup(api: UserApi) -> None:
        async def mw(inv: Any, nxt: Any) -> Any:
            order.append("middleware")
            return await nxt(inv)

        def pick(n: Annotated[int, Ask("N: ", using=ask)]) -> int:
            order.append("fn")
            return n

        api.add_middleware(mw)
        register(api, pick, "t-pick")

    async with core(setup) as (api, _):
        assert await api.commands.run("t-pick") == 7
        assert order == ["middleware", "using:N: ", "fn"]


@async_test
async def test_ask_int_always_prompts() -> None:
    got: list[int] = []

    def setup(api: UserApi) -> None:
        editing(api)

        def count(n: Annotated[int, Ask("Count: ")]) -> None:
            got.append(n)

        register(api, count, "t-count")

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        client.keyboard.pend(count=3)
        task = asyncio.create_task(api.commands.run("t-count"))
        await until(lambda: client.prompt.active is not None)
        await d.type("4")
        await d.press("RET")
        await task
        assert got == [4]


@async_test
async def test_ask_int_answer_that_does_not_parse_raises_valueerror() -> None:
    def setup(api: UserApi) -> None:
        editing(api)

        def count(n: Annotated[int, Ask("Count: ")]) -> int:
            return n

        register(api, count, "t-count")

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        task = asyncio.create_task(api.commands.run("t-count"))
        await until(lambda: client.prompt.active is not None)
        await d.type("abc")
        await d.press("RET")
        with pytest.raises(ValueError):
            await task


@async_test
async def test_ask_bool_confirms() -> None:
    def setup(api: UserApi) -> None:
        editing(api)

        def sure(ok: Annotated[bool, Ask("Sure? ")]) -> bool:
            return ok

        register(api, sure, "t-sure")

    async with core(setup) as (api, d):
        assert d is not None
        client = api.active_client()
        assert client is not None
        task = asyncio.create_task(api.commands.run("t-sure"))
        await until(lambda: client.prompt.active is not None)
        assert [c.value for c in client.prompt.active.candidates] == [True, False]  # type: ignore[union-attr]
        await d.press("RET")
        assert await task is True


@async_test
async def test_ask_on_a_type_it_cannot_ask_for_is_rejected_at_register() -> None:
    async with core() as (api, _):

        @command("t-list")
        def bad(xs: Annotated[list[int], Ask("Xs: ")]) -> None:
            pass

        with pytest.raises(ValueError):
            api.register_command(bad)


@async_test
async def test_ask_with_unresolvable_annotation_is_rejected_at_register() -> None:
    async with core() as (api, _):

        @command("t-unresolvable")
        def bad(x: "Annotated[NoSuchType, Ask('X: ')]") -> None:  # type: ignore[name-defined]  # noqa: F821
            pass

        with pytest.raises(ValueError):
            api.register_command(bad)


@async_test
async def test_unattended_ask_raises_unattended_without_prompting() -> None:
    async with core() as (api, _):

        def greet(name: Annotated[str, Ask("Name: ")]) -> str:
            return name

        register(api, greet, "t-greet")
        client = api.active_client()
        assert client is not None
        with pytest.raises(Unattended):
            await api.commands.run("t-greet", unattended=True)
        assert client.prompt.active is None


@async_test
async def test_unattended_prompt_call_in_command_raises_unattended() -> None:
    async with core() as (api, _):

        async def asks(ctx: CommandContext) -> str:
            return await ctx.prompt.read_text("Q: ")

        register(api, asks, "t-asks")
        with pytest.raises(Unattended):
            await api.commands.run("t-asks", unattended=True)


@async_test
async def test_context_unattended_says_whether_the_run_may_ask() -> None:
    async with core() as (api, _):

        def mode(ctx: CommandContext) -> bool:
            return ctx.unattended

        async def outer() -> bool:
            return await api.commands.run("t-mode")  # a run started from an unattended one

        register(api, mode, "t-mode")
        register(api, outer, "t-outer")
        assert await api.commands.run("t-mode") is False
        assert await api.commands.run("t-mode", unattended=True) is True
        assert await api.commands.run("t-outer", unattended=True) is True


@pytest.mark.security
@async_test
async def test_secret_argument_absent_from_events_but_reaches_function() -> None:
    async with core() as (api, _):
        got: list[str] = []

        def login(user: str, password: Annotated[str, Ask("Password: ", secret=True)]) -> None:
            got.append(password)

        register(api, login, "t-login")
        await api.commands.run("t-login", user="me", password="hunter2")
        assert got == ["hunter2"]
        (rec,) = [r for r in logged(api, CommandInvoked) if r.event.command == "t-login"]
        assert dict(rec.event.args) == {"user": "me"}
        assert all("hunter2" not in repr(r.event) for r in api.events.recent(limit=10**6))


@async_test
async def test_labelled_source_run_is_attended() -> None:
    """A label is attribution only; unattended is the caller's choice."""
    async with core() as (api, _):
        seen: list[tuple[str, bool]] = []

        async def mw(inv: Any, nxt: Any) -> Any:
            seen.append((inv.source, inv.unattended))
            return await nxt(inv)

        api.add_middleware(mw)
        register(api, lambda: None, "t-noop")
        agent = api.child("agent", label="Agent")
        with agent.acting():
            await api.commands.run("t-noop")
        assert seen == [("user:agent", False)]


# --- Agent Permissions: consequence and chosen ------------------------------------------------


@async_test
async def test_spec_consequence_is_the_marks() -> None:
    async with core(attach=False) as (api, _):

        @command("t-delete", consequence="delete the file at the path given")
        def f() -> None:
            """Delete a file."""

        api.register_command(f)
        spec = api.commands.get("t-delete")
        assert spec is not None and spec.consequence == "delete the file at the path given"


@async_test
async def test_spec_consequence_defaults_to_the_docs_first_line() -> None:
    async with core(attach=False) as (api, _):

        @command("t-delete")
        def f() -> None:
            """Delete a file.

            More about it.
            """

        api.register_command(f)
        spec = api.commands.get("t-delete")
        assert spec is not None and spec.consequence == "Delete a file."


@async_test
async def test_register_command_rejects_a_parameter_named_chosen() -> None:
    @command("t-bad")
    def bad(chosen: bool = False) -> None:
        pass

    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_command(bad)
        assert api.commands.get("t-bad") is None


@async_test
async def test_chosen_is_not_an_argument_of_the_command() -> None:
    async with core(attach=False) as (api, _):

        def f(ctx: CommandContext) -> str:
            return "ran"

        register(api, f, "t-plain")
        assert await api.commands.run("t-plain", chosen=True) == "ran"
        [invoked] = [r.event for r in logged(api, CommandInvoked) if r.event.command == "t-plain"]
        assert "chosen" not in dict(invoked.args)


@async_test
async def test_a_chosen_nested_run_by_the_user_runs_unchecked() -> None:
    async with core(attach=False) as (api, _):
        ran: list[str] = []
        register(api, lambda: ran.append("inner"), "t-inner")

        async def outer() -> None:
            await api.commands.run("t-inner", chosen=True)

        register(api, outer, "t-outer")
        await api.commands.run("t-outer")
        assert ran == ["inner"]


@async_test
async def test_a_root_arg_is_one_str_passed_by_name() -> None:
    def not_str(cwd: Annotated[int, RootArg()] = 0) -> None: ...
    def positional(cwd: Annotated[str, RootArg()] = "", /) -> None: ...
    def two(a: Annotated[str, RootArg()] = "", b: Annotated[str, RootArg()] = "") -> None: ...
    def good(query: str = "", cwd: Annotated[str | None, RootArg()] = None) -> None: ...

    async with core(attach=False) as (api, _):
        for bad in (not_str, positional, two):
            with pytest.raises(ValueError, match="RootArg"):
                register(api, bad, "t-bad")
        spec = api.commands.get(register(api, good, "t-good").name)
        assert spec is not None and [p.name for p in spec.params if p.root] == ["cwd"]
