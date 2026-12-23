"""Interface contract for Spans and the Profile (runtime/trace.py).

Each test starts a core with ``start_core(init=...)`` and observes it only
through ``api.profile``, so any conforming implementation passes.
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

import asyncio
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated

import pytest

from kelpye.interfaces.core_settings import PROFILE_MAX_SPANS
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.command import Ask, CommandContext, Invocation, Next, command
from kelpye.interfaces.runtime.events import CommandInvoked, Event, EventRecord
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.trace import CORE_TEXT_ATTRS, LABEL, Label, SpanRecord
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view import View

from tests.unit.interfaces.runtime.trace_harness import (
    ancestors,
    core,
    named,
    press,
    records,
    run,
)
from tests.unit.interfaces.harness import cmd


@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int


@dataclass(frozen=True, kw_only=True)
class Pong(Event):
    n: int


def everything(api: UserApi) -> str:
    """Every recorded record, as text, for "never recorded" checks."""
    return "\n".join(repr(r) for r in records(api))


def noop_command(api: UserApi, name: str = "t-noop") -> None:
    @command(name)
    def fn() -> None:
        pass

    api.register_command(fn)


# --- recording on and off ------------------------------------------------------


def test_off_by_default() -> None:
    async def go() -> None:
        async with core(noop_command) as (api, _):
            await api.commands.run("t-noop")
            assert api.profile.recording is False
            assert list(api.profile.costs()) == []
            assert list(api.profile.turns()) == []

    run(go())


def test_span_is_shared_noop_while_off() -> None:
    async def go() -> None:
        async with core() as (api, _):
            with api.span("t.a") as a, api.span("t.b") as b:
                assert a is b
                assert a.recording is False

    run(go())


@pytest.mark.security
def test_span_rejects_bad_names_and_attributes_even_while_off() -> None:
    async def go() -> None:
        async with core() as (api, _):
            for bad in ("Bad", "t a", "", "t/x", "x" * 65):
                with pytest.raises(ValueError):
                    with api.span(bad):
                        pass
            with pytest.raises(TypeError):
                with api.span("t.x", k="text"):  # type: ignore[arg-type]
                    pass
            with api.span("t.x") as span:
                with pytest.raises(ValueError):
                    span.set("kelpye.owner", 1)
                with pytest.raises(ValueError):
                    span.set("Bad Key", 1)
                with pytest.raises(TypeError):
                    span.set("k", "text")  # type: ignore[arg-type]

    run(go())


def test_start_clears_and_stop_keeps() -> None:
    async def go() -> None:
        async with core(noop_command) as (api, _):
            api.profile.start()
            await api.commands.run("t-noop")
            api.profile.stop()
            assert api.profile.recording is False
            kept = named(api, "command")
            assert kept
            await api.commands.run("t-noop")
            assert named(api, "command") == kept  # nothing recorded while stopped
            api.profile.start()
            assert records(api) == []

    run(go())


def test_ring_buffer_keeps_at_most_max_spans() -> None:
    async def go() -> None:
        async def setup(api: UserApi) -> None:
            noop_command(api)
            api.values.set(PROFILE_MAX_SPANS, 20)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-noop")
            first = api.profile.turns(limit=10**9)
            for _ in range(50):
                await api.commands.run("t-noop")
            assert sum(c.count for c in api.profile.costs()) <= 20
            assert len(records(api)) <= 20
            evicted = [r for r in first if r.parent is None]
            assert evicted and all(list(api.profile.tree(r.id)) == [] for r in evicted)

    run(go())


# --- structure and attribution -------------------------------------------------


def test_one_key_is_one_input_root() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            noop_command(api)
            api.keymap.bind(KeyBind("C-c t", cmd("t-noop")))

        async with core(setup) as (api, session):
            api.profile.start()
            await press(session, "C-c t")
            roots = [r for r in api.profile.turns(limit=10**9) if r.name == "input"]
            assert len(roots) == 2  # one per chord
            names = {r.name for root in roots for r in api.profile.tree(root.id)}
            assert {"key.dispatch", "command", "frame.build"} <= names

    run(go())


def test_command_span_is_owned_by_its_plugin_and_names_its_invocation() -> None:
    async def go() -> None:
        seen: list[int] = []

        def setup(api: UserApi) -> None:
            @command("t-mark")
            def fn(ctx: CommandContext) -> None:
                seen.append(ctx.invocation)

            api.register_command(fn)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-mark")
            [span] = named(api, "command")
            assert span.owner == "user"
            assert span.event == seen[0]
            assert ("kelpye.command", "t-mark") in span.attrs
            invoked = api.events.get(seen[0])
            assert invoked is not None and isinstance(invoked.event, CommandInvoked)

    run(go())


def test_each_middleware_has_its_own_span() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            noop_command(api)

            async def passthrough(inv: Invocation, next: Next) -> object:
                return await next(inv)

            api.add_middleware(passthrough)
            api.add_middleware(passthrough)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-noop")
            spans = named(api, "middleware")
            assert len(spans) == 2
            assert all(s.owner == "user" for s in spans)
            [cmd] = named(api, "command")
            assert any(a.name == "middleware" for a in ancestors(api, cmd))

    run(go())


def test_each_subscription_gets_a_delivery_span_owned_by_its_subscriber() -> None:
    async def go() -> None:
        ids: list[int] = []

        def setup(api: UserApi) -> None:
            api.subscribe(Ping, lambda rec: ids.append(rec.id))
            agent = api.child("agent", label="Agent")
            agent.subscribe(Ping, lambda rec: None)

        async with core(setup) as (api, _):
            api.profile.start()
            await _emit_ping(api)
            spans = named(api, "event.deliver")
            assert {s.owner for s in spans} == {"user", "user:agent"}
            assert all(s.event == ids[0] for s in spans)
            assert all(("kelpye.event.type", f"{Ping.__module__}.{Ping.__qualname__}") in s.attrs for s in spans)

    run(go())


async def _emit_ping(api: UserApi, n: int = 1) -> None:
    """Emit from a command, so delivery happens in the normal drain."""
    from kelpye.interfaces.config.scope import GLOBAL_PATH

    @command(f"t-ping-{n}")
    def fn() -> None:
        api.emit(Ping(scope=GLOBAL_PATH, n=n))

    api.register_command(fn)
    await api.commands.run(f"t-ping-{n}")


def test_delivery_spans_follow_causes() -> None:
    async def go() -> None:
        from kelpye.interfaces.config.scope import GLOBAL_PATH

        pong_cause: list[int | None] = []

        def setup(api: UserApi) -> None:
            api.subscribe(Ping, lambda rec: api.emit(Pong(scope=GLOBAL_PATH, n=rec.event.n)))
            api.subscribe(Pong, lambda rec: pong_cause.append(rec.cause))

        async with core(setup) as (api, _):
            api.profile.start()
            await _emit_ping(api)
            [ping_delivery] = [s for s in named(api, "event.deliver") if s.event == pong_cause[0]]
            pong_deliveries = [s for s in named(api, "event.deliver") if s.event != pong_cause[0]]
            assert pong_deliveries
            for pong in pong_deliveries:
                assert ping_delivery in ancestors(api, pong)
            for span in api.profile.for_event(pong_cause[0]):
                assert span.event == pong_cause[0]

    run(go())


def test_view_decorator_spans_sit_under_frame_build() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            api.view_decorator(lambda view, first, last: ())

        async with core(setup) as (api, session):
            api.profile.start()
            api.keymap.bind(KeyBind("C-c t", cmd("t-noop")))
            noop_command(api)
            await press(session, "C-c t")
            spans = named(api, "view.decorate")
            assert spans and all(s.owner == "user" for s in spans)
            assert all(any(a.name == "frame.build" for a in ancestors(api, s)) for s in spans)

    run(go())


def test_spans_inside_acting_belong_to_the_child() -> None:
    async def go() -> None:
        async with core() as (api, _):
            agent = api.child("agent", label="Agent")
            api.profile.start()
            with agent.acting():
                with agent.span("t.work", n=3):
                    pass
            [span] = named(api, "t.work")
            assert span.owner == "user:agent"
            assert ("n", 3) in span.attrs

    run(go())


def test_async_callback_spans_descend_from_its_delivery() -> None:
    async def go() -> None:
        done = asyncio.Event()

        def setup(api: UserApi) -> None:
            async def on_ping(rec: EventRecord[Ping]) -> None:
                await asyncio.sleep(0)
                with api.span("t.inner"):
                    pass
                done.set()

            api.subscribe(Ping, on_ping)

        async with core(setup) as (api, _):
            api.profile.start()
            await _emit_ping(api)
            await done.wait()
            [inner] = named(api, "t.inner")
            assert any(a.name == "event.deliver" for a in ancestors(api, inner))

    run(go())


def test_failing_callback_span_is_marked_failed() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            def boom(rec: EventRecord[Ping]) -> None:
                raise RuntimeError("boom")

            api.subscribe(Ping, boom)

        async with core(setup) as (api, _):
            api.profile.start()
            await _emit_ping(api)
            [span] = named(api, "event.deliver")
            assert span.failed and span.owner == "user"

    run(go())


def test_costs_are_summed_per_name_and_owner_largest_first() -> None:
    async def go() -> None:
        async with core(noop_command) as (api, _):
            api.profile.start()
            for _ in range(3):
                await api.commands.run("t-noop")
            costs = list(api.profile.costs())
            assert costs == sorted(costs, key=lambda c: c.total_ns, reverse=True)
            [cmd] = [c for c in costs if (c.name, c.owner) == ("command", "user")]
            assert cmd.count == 3
            assert cmd.max_ns <= cmd.total_ns

    run(go())


def test_waiting_for_the_user_is_its_own_span() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-ask")
            async def fn(ctx: CommandContext) -> None:
                await ctx.prompt.read_text("Name: ")

            api.register_command(fn)
            api.keymap.bind(KeyBind("C-c a", fn))

        async with core(setup) as (api, session):
            api.profile.start()
            await press(session, "C-c a C-g")  # C-g cancels the prompt
            [wait] = named(api, "prompt.wait")
            [cmd] = named(api, "command")
            assert wait.owner == "core"
            assert cmd in ancestors(api, wait)

    run(go())


def test_engine_calls_are_spanned_with_sizes() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-edit")
            def fn(buffer: Buffer) -> None:
                at = Position(0, 0)
                buffer.apply([TextEdit(Range(at, at), "ab")])

            api.register_command(fn)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-edit")
            [span] = named(api, "engine.storage.apply")
            assert ("kelpye.edits", 1) in span.attrs

    run(go())


# --- native spans (native/src/interfaces/trace.rs) -------------------------------

def edit_command(api: UserApi) -> None:
    @command("t-edit")
    def fn(buffer: Buffer) -> None:
        at = Position(0, 0)
        buffer.apply([TextEdit(Range(at, at), "ab")])

    api.register_command(fn)


def native(api: UserApi) -> list[SpanRecord]:
    return [r for r in records(api) if r.name.startswith("native.")]


def test_native_spans_hang_under_the_python_span_that_called_in() -> None:
    async def go() -> None:
        async with core(edit_command) as (api, _):
            api.profile.start()
            await api.commands.run("t-edit")
            [engine] = named(api, "engine.storage.apply")
            [rope] = named(api, "native.rope.apply")
            assert rope.parent == engine.id
            assert rope.owner == "core"
            assert all(not isinstance(value, str) for _, value in rope.attrs)  # the rope records no Labels

    run(go())


def test_native_spans_are_recorded_only_while_recording() -> None:
    async def go() -> None:
        async with core(edit_command) as (api, _):
            api.profile.start()
            await api.commands.run("t-edit")
            api.profile.stop()
            await api.commands.run("t-edit")
            assert len(named(api, "native.rope.apply")) == 1

    run(go())


@pytest.mark.security
def test_no_native_spans_while_a_secret_prompt_is_active() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            edit_command(api)

            @command("t-secret")
            async def secret(ctx: CommandContext) -> None:
                await ctx.prompt.read_text("Password: ", secret=True)

            @command("t-insert")
            def insert(ctx: CommandContext, view: View) -> None:
                assert ctx.key is not None and ctx.key.text is not None
                at = view.selections.main.head
                view.buffer.apply([TextEdit(Range(at, at), ctx.key.text)])

            @command("t-accept")
            def accept(ctx: CommandContext) -> None:
                ctx.prompt.accept()

            for fn in (secret, insert, accept):
                api.register_command(fn)
            api.keymap.bind(KeyBind("C-c s", secret))
            api.keymap.bind(KeyBind("RET", accept))
            api.keymap.set_default(insert)

        async with core(setup) as (api, session):
            api.profile.start()
            await api.commands.run("t-edit")
            await press(session, "C-c s")
            before = len(native(api))
            assert before > 0
            await press(session, "k w 8")
            assert len(native(api)) == before
            await press(session, "RET")

    run(go())


def test_a_raising_anchor_leaves_the_call_unrecorded_and_is_reported_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_native.trace_start``: an ``anchor()`` that raises never breaks the
    instrumented call; its first error goes to ``sys.unraisablehook``."""
    import sys
    import time

    from kelpye import _native

    reported: list[type[BaseException] | None] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: reported.append(type(u.exc_value)))

    def anchor() -> tuple[int, int] | None:
        raise RuntimeError("anchor failed")

    _native.trace_start(time.monotonic_ns(), 100, anchor)
    try:
        storage = _native.RopeStorage("")
        at = Position(0, 0)
        for _ in range(2):
            storage.apply((TextEdit(Range(at, at), "a"),))
        assert str(storage.snapshot()) == "aa"
        assert _native.drain_spans() == []
    finally:
        _native.trace_stop()
    assert reported == [RuntimeError]


# --- Labels: the only text a Plugin records --------------------------------------


@pytest.mark.parametrize("good", ["python", "Gruvbox-Dark", "c_sharp", "v1.2+rc", "a" * 48])
def test_a_label_is_a_short_name(good: str) -> None:
    assert Label(good) == good and Label.parse(good) == good


@pytest.mark.security
@pytest.mark.parametrize(
    "bad", ["", "a" * 49, "two words", "line\n", "a/b", "/etc/passwd", "https://x", "me@host", "-x", ".x", "é"]
)
def test_text_that_is_not_a_name_is_never_a_label(bad: str) -> None:
    with pytest.raises(ValueError):
        Label(bad)
    assert Label.parse(bad) is None


def test_a_plugin_records_a_label_and_never_plain_text() -> None:
    async def go() -> None:
        async with core() as (api, _):
            api.profile.start()
            with api.span("t.x", theme=Label("modus")) as span:
                span.set("grammar", Label("python"))
                with pytest.raises(TypeError):
                    span.set("text", "python")  # type: ignore[arg-type]  # plain str: must be deliberate
            [record] = named(api, "t.x")
            assert {("theme", "modus"), ("grammar", "python")} <= set(record.attrs)
            assert all(type(v) is not Label for _, v in record.attrs)

    run(go())


# --- security: spans carry no content ------------------------------------------


@pytest.mark.security
def test_only_core_keys_carry_text() -> None:
    async def go() -> None:
        async def setup(api: UserApi) -> None:
            noop_command(api)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-noop")
            with api.span("t.x", a=1, b=2.5, c=True):
                pass
            for record in records(api):
                for key, value in record.attrs:
                    if isinstance(value, str):
                        assert key in CORE_TEXT_ATTRS or LABEL.fullmatch(value)

    run(go())


@pytest.mark.security
def test_host_io_is_spanned_without_paths(tmp_path: object) -> None:
    secret_name = "zq-private-name-7f3e.txt"

    async def go() -> None:
        from pathlib import Path

        assert isinstance(tmp_path, Path)
        file = tmp_path / secret_name
        file.write_text("hello\n")
        async with core() as (api, _):
            api.profile.start()
            await api.buffers.open(Location(LOCAL, PurePosixPath(str(file))))
            spans = named(api, "host.read")
            assert spans and all(("kelpye.host", "local") in s.attrs for s in spans)
            assert secret_name not in everything(api)
            assert "hello" not in everything(api)

    run(go())


@pytest.mark.security
def test_process_arguments_are_never_recorded() -> None:
    token = "tok-9c2d-never-recorded"

    async def go() -> None:
        async with core() as (api, _):
            api.profile.start()
            host = await api.host(LOCAL)
            process = await host.spawn(["true", token])
            await process.wait()
            assert named(api, "host.spawn")
            assert token not in everything(api)

    run(go())


@pytest.mark.security
def test_secret_arguments_are_never_recorded() -> None:
    secret = "hunter2-5b1e-secret"

    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-login")
            def fn(password: Annotated[str, Ask("Password: ", secret=True)]) -> None:
                pass

            api.register_command(fn)

        async with core(setup) as (api, _):
            api.profile.start()
            await api.commands.run("t-login", password=secret)
            assert named(api, "command")
            assert secret not in everything(api)

    run(go())


@pytest.mark.security
def test_nothing_is_recorded_while_a_secret_prompt_is_active() -> None:
    async def go() -> None:
        typed: list[str] = []

        def setup(api: UserApi) -> None:
            @command("t-secret")
            async def fn(ctx: CommandContext) -> None:
                typed.append(await ctx.prompt.read_text("Password: ", secret=True))

            @command("t-insert")
            def insert(ctx: CommandContext, view: View) -> None:
                assert ctx.key is not None and ctx.key.text is not None
                at = view.selections.main.head
                view.buffer.apply([TextEdit(Range(at, at), ctx.key.text)])

            @command("t-accept")
            def accept(ctx: CommandContext) -> None:
                ctx.prompt.accept()

            for fn_ in (fn, insert, accept):
                api.register_command(fn_)
            api.keymap.bind(KeyBind("C-c s", fn))
            api.keymap.bind(KeyBind("RET", accept))
            api.keymap.set_default(insert)

        async with core(setup) as (api, session):
            api.profile.start()
            await press(session, "C-c s")
            before = {r.id for r in records(api)}
            await press(session, "k w 8 RET")
            assert typed == ["kw8"]
            added = [r for r in records(api) if r.id not in before]
            assert [r for r in added if r.name in ("input", "key.dispatch")] == []
            assert "kw8" not in everything(api)

    run(go())


@pytest.mark.security
def test_keys_and_typed_text_are_never_recorded() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-insert")
            def insert(ctx: CommandContext, view: View) -> None:
                assert ctx.key is not None and ctx.key.text is not None
                at = view.selections.main.head
                view.buffer.apply([TextEdit(Range(at, at), ctx.key.text)])

            api.register_command(insert)
            api.keymap.set_default(insert)

        async with core(setup) as (api, session):
            api.profile.start()
            await press(session, "q j x")
            assert len([r for r in records(api) if r.name == "input"]) == 3
            for record in records(api):
                assert "qjx" not in repr(record)
                assert all(value not in ("q", "j", "x") for _, value in record.attrs)

    run(go())


@pytest.mark.security
def test_plugins_cannot_attach_exporters() -> None:
    async def go() -> None:
        async with core() as (api, _):
            agent = api.child("agent", label="Agent")
            for surface in (api, agent, api.profile):
                assert not hasattr(surface, "add_processor")

    run(go())


def _records_are_frozen(record: SpanRecord) -> None:
    """SpanRecord is a value: frozen, so a consumer can't rewrite history."""
    with pytest.raises(AttributeError):
        record.owner = "core"  # type: ignore[misc]


def test_span_record_is_immutable() -> None:
    from kelpye.interfaces.runtime.trace import SpanId

    _records_are_frozen(SpanRecord(SpanId(1), None, "t", "user", 0, 1))
