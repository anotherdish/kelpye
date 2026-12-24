"""Interface contract for Providers: ``Registrar.add_provider``, ``ask``,
``ask_one`` and ``describe_providers`` (runtime/provider.py,
runtime/extension.py).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, Provenance
from kelpye.interfaces.core_settings import (
    PROVIDERS_DISABLED,
    PROVIDERS_LABELLED_EDITS,
    PROVIDERS_ORDER,
    PROVIDERS_TIMEOUT,
)
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace
from kelpye.interfaces.runtime.command import Unattended
from kelpye.interfaces.runtime.events import Event, ProvidersChanged
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.runtime.provider import (
    Answer,
    Asking,
    BufferRequest,
    DisabledProvider,
    Excluded,
    Handler,
    Miss,
    ProviderGone,
    ProviderId,
    ProviderRef,
    Request,
)
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from tests.unit.interfaces.harness import async_test, core, edit, file, logged, view, workspace
from tests.unit.interfaces.runtime.trace_harness import named


@dataclass(frozen=True, kw_only=True)
class Ping(Request[str]):
    name: ClassVar[str] = "t-ping"


@dataclass(frozen=True, kw_only=True)
class LoudPing(Ping):
    name: ClassVar[str] = "t-loud-ping"


@dataclass(frozen=True, kw_only=True)
class Fix(Request[str]):
    name: ClassVar[str] = "t-fix"
    edits: ClassVar[bool] = True


@dataclass(frozen=True, kw_only=True)
class Hover(BufferRequest[str]):
    name: ClassVar[str] = "t-hover"


@dataclass(frozen=True, kw_only=True)
class Made(Event):
    pass


type Fn = Callable[[Any], Awaitable[str | None]]


def says(value: str | None) -> Fn:
    async def fn(_: Any) -> str | None:
        return value

    return fn


def gated(gate: asyncio.Event, value: str | None) -> Fn:
    async def fn(_: Any) -> str | None:
        await gate.wait()
        return value

    return fn


def forever(started: asyncio.Event, cancelled: asyncio.Event) -> Fn:
    async def fn(_: Any) -> str | None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return None

    return fn


def ping(fn: Fn) -> Handler[str]:
    return Ping.answered_by(fn)


def plugin(plugin_name: str, activate: Callable[[PluginApi], None]) -> type[Plugin]:
    class P(Plugin):
        name: ClassVar[str] = plugin_name

        def activate(self, api: PluginApi) -> None:
            activate(api)

    return P


async def values(asking: Asking[str]) -> list[str]:
    return [a.value async for a in asking]


async def asked(api: Registrar, request: Request[str], at: Any = None) -> list[str]:
    """Names of the Providers asked, best rank first."""
    async with api.ask(request, at=at) as asking:
        return [p.name for p in asking.providers]


def ranked(answers: Any) -> list[tuple[str, int]]:
    return [(a.value, a.rank) for a in answers]


# --- value types ----------------------------------------------------------------------


def test_request_name_checked_when_class_made() -> None:
    with pytest.raises(ValueError):

        @dataclass(frozen=True, kw_only=True)
        class Bad(Request[str]):
            name: ClassVar[str] = "Bad Name"


@async_test
async def test_buffer_request_takes_the_buffers_version() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        edit(b, Position(0, 0), "x")
        assert Hover(buffer=b).version == b.version


def test_provider_ref_equal_by_id_only() -> None:
    a = ProviderRef(ProviderId(1), "a", Provenance("user", GLOBAL), None, frozenset({Ping}))
    assert a == ProviderRef(ProviderId(1), "b", Provenance("p", GLOBAL), "L", frozenset())
    assert hash(a) == hash(ProviderRef(ProviderId(1), "b", Provenance("p", GLOBAL), "L", frozenset()))
    assert a != ProviderRef(ProviderId(2), "a", Provenance("user", GLOBAL), None, frozenset({Ping}))


def test_disabled_provider_needs_a_valid_name_or_request() -> None:
    with pytest.raises(ValueError):
        DisabledProvider()
    for bad in ({"name": "Bad Name"}, {"request": "Hover"}):
        with pytest.raises(ValueError):
            DisabledProvider(**bad)
    assert DisabledProvider(name="a").request is None


def test_answered_by_pairs_the_type_and_function() -> None:
    fn = says("x")
    assert Ping.answered_by(fn) == Handler(Ping, fn)


def test_acts_flag() -> None:
    @dataclass(frozen=True, kw_only=True)
    class Run(Request[str]):
        name: ClassVar[str] = "t-run"
        acts: ClassVar[bool] = True

    assert (Ping.acts, Fix.acts, Run.acts) == (False, False, True)


# --- asking ---------------------------------------------------------------------------


@async_test
async def test_ask_yields_answers_along_scope_path() -> None:
    async with core(attach=False) as (api, _):
        b, other = api.buffers.create("b"), api.buffers.create("other")
        g = api.add_provider("global", ping(says("g")), Hover.answered_by(says("hg")))
        api.in_scope(b).add_provider("local", ping(says("b")), Hover.answered_by(says("hb")))
        api.in_scope(other).add_provider("elsewhere", ping(says("o")))
        api.add_provider("loud", LoudPing.answered_by(says("loud")))

        assert (g.name, g.provenance, g.label, g.requests) == ("global", Provenance("user", GLOBAL), None,
                                                               frozenset({Ping, Hover}))
        async with api.ask(Ping(), at=b) as asking:
            assert [p.name for p in asking.providers] == ["local", "global"]
            assert sorted(await values(asking)) == ["b", "g"]
        async with api.ask(Ping()) as asking:  # at None: GLOBAL
            assert await values(asking) == ["g"]
        async with api.ask(Hover(buffer=b)) as asking:  # at None: the request's Buffer
            assert sorted(await values(asking)) == ["hb", "hg"]
        assert await asked(api, LoudPing(), b) == ["loud"]  # exact type only


@async_test
async def test_order_is_scope_layer_plugin_rank_not_registration_time() -> None:
    apis: dict[str, PluginApi] = {}

    def p2_activate(papi: PluginApi) -> None:
        papi.add_provider("p2", ping(says("p2")))
        papi.preset("chosen").add_provider("p2-preset", ping(says("p2-preset")))

    p1 = plugin("p1", lambda papi: apis.__setitem__("p1", papi))
    p2 = plugin("p2", p2_activate)

    def setup(api: Any) -> None:
        api.enable(p1)
        api.enable(p2)

    async with core(setup, attach=False) as (api, _):
        b = api.buffers.create("b")
        apis["p1"].in_scope(b).add_provider("p1-buffer", ping(says("p1-buffer")))
        api.add_provider("user", ping(says("user")))
        apis["p1"].add_provider("p1", ping(says("p1")))
        # Registered p2, p2-preset, p1-buffer, user, p1: neither oldest nor newest first.
        assert await asked(api, Ping(), b) == ["p1-buffer", "user", "p2-preset", "p2", "p1"]


@async_test
async def test_providers_order_moves_named_first() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        api.in_scope(b).add_provider("near", ping(says("near")))
        api.add_provider("user", ping(says("user")))
        api.child("c").add_provider("far", ping(says("far")))
        assert await asked(api, Ping(), b) == ["near", "user", "far"]

        api.values.set(PROVIDERS_ORDER, ("far", "missing", "user"))
        async with api.ask(Ping(), at=b) as asking:
            assert [p.name for p in asking.providers] == ["far", "user", "near"]
            assert ranked(await asking.collect()) == [("far", 0), ("user", 1), ("near", 2)]


@async_test
async def test_closer_same_name_shadows_farther() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        api.add_provider("lsp", ping(says("global")))
        api.child("c").in_scope(b).add_provider("lsp", ping(says("buffer")))
        async with api.ask(Ping(), at=b) as asking:
            assert await values(asking) == ["buffer"]
        async with api.ask(Ping()) as asking:
            assert await values(asking) == ["global"]


@async_test
async def test_reregister_same_name_scope_shadows_until_closed() -> None:
    async with core(attach=False) as (api, _):
        api.add_provider("lsp", ping(says("old")))
        newer = api.child("reloaded")  # lower Layer than the user, still shadows: same name and Scope
        newer.add_provider("lsp", ping(says("new")))
        async with api.ask(Ping()) as asking:
            assert await values(asking) == ["new"]
        newer.close()
        async with api.ask(Ping()) as asking:
            assert await values(asking) == ["old"]


@async_test
async def test_disabled_by_name_by_request_and_both() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        for name in ("a", "b"):
            api.child(name).add_provider(name, ping(says(name)), Hover.answered_by(says(name)))

        async def both() -> tuple[list[str], list[str]]:
            return sorted(await asked(api, Ping(), b)), sorted(await asked(api, Hover(buffer=b)))

        cases = [
            (DisabledProvider(name="a"), (["b"], ["b"])),
            (DisabledProvider(request="t-ping"), ([], ["a", "b"])),
            (DisabledProvider(name="a", request="t-ping"), (["b"], ["a", "b"])),
        ]
        for entry, expected in cases:
            api.values.set(PROVIDERS_DISABLED, frozenset({entry}))
            assert await both() == expected, entry
        api.values.set(PROVIDERS_DISABLED, frozenset())
        api.in_scope(b).values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="a")}))
        assert sorted(await asked(api, Ping())) == ["a", "b"]
        assert await asked(api, Ping(), b) == ["b"]


@pytest.mark.security
@async_test
async def test_disabled_from_untrusted_directory_ignored(tmp_path: Path) -> None:
    workspace(tmp_path, '"providers.disabled" = [{name = "a"}]\n')
    async with core(attach=False) as (api, _):
        api.add_provider("a", Hover.answered_by(says("a")))
        b = await api.buffers.open(file(tmp_path, "ws/x.txt"))
        assert b.containing_workspace is not None
        assert await asked(api, Hover(buffer=b)) == ["a"]
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        assert await asked(api, Hover(buffer=b)) == []


@pytest.mark.security
@async_test
async def test_labelled_provider_hidden_for_edit_requests_unless_setting() -> None:
    def providers(api: Registrar) -> ProviderRef:
        api.add_provider("user", Fix.answered_by(says("user")))
        agent = api.child("agent", label="Agent")
        return agent.add_provider("agent", ping(says("agent")), Fix.answered_by(says("agent")))

    async with core(attach=False) as (api, _):
        ref = providers(api)
        assert ref.label == "Agent"
        assert await asked(api, Ping()) == ["agent"]
        assert await asked(api, Fix()) == ["user"]
    async with core(lambda api: api.values.set(PROVIDERS_LABELLED_EDITS, True), attach=False) as (api, _):
        providers(api)  # user_only: set by init.py, here the setup
        assert sorted(await asked(api, Fix())) == ["agent", "user"]


@dataclass(frozen=True, kw_only=True)
class EditorOnly(Request[str]):
    name: ClassVar[str] = "t-editor-only"
    labelled_providers: ClassVar[bool] = False


def test_request_flags_default_to_open() -> None:
    assert (Ping.asked_by_agents, Ping.labelled_providers) == (True, True)
    assert EditorOnly.labelled_providers is False


@pytest.mark.security
@async_test
async def test_labelled_providers_never_asked_when_the_request_says_so() -> None:
    async with core(lambda api: api.values.set(PROVIDERS_LABELLED_EDITS, True), attach=False) as (api, _):
        called: list[str] = []

        def note(who: str) -> Fn:
            async def fn(_: Any) -> str:
                called.append(who)
                return who

            return fn

        api.add_provider("mine", EditorOnly.answered_by(note("mine")))
        ref = api.child("agent", label="Agent").add_provider("theirs", EditorOnly.answered_by(note("theirs")))
        assert [a.value for a in await api.ask(EditorOnly()).collect()] == ["mine"]
        assert await api.ask_one(ref, EditorOnly()) is None
        [info] = [i for i in api.describe_providers(EditorOnly) if i.provider == ref]
        assert (info.rank, info.excluded, info.by) == (None, Excluded.LABELLED, None)
        assert called == ["mine"]


async def three(api: Registrar, b: Buffer, f0: Fn, f1: Fn, f2: Fn) -> None:
    """Providers r0, r1, r2 ranked in that order at ``b``."""
    api.in_scope(b).add_provider("r0", ping(f0))
    api.add_provider("r1", ping(f1))
    api.child("c").add_provider("r2", ping(f2))


@async_test
async def test_first_waits_for_better_rank_then_cancels_rest() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        gate, started, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
        await three(api, b, gated(gate, "best"), says("fast"), forever(started, cancelled))
        asking = api.ask(Ping(), at=b)
        first = asyncio.ensure_future(asking.first())
        await started.wait()
        await asyncio.sleep(0.05)
        assert not first.done()  # r1 answered, but r0 is better and still running
        gate.set()
        answer = await first
        assert answer is not None and (answer.value, answer.rank, answer.provider.name) == ("best", 0, "r0")
        await asyncio.wait_for(cancelled.wait(), 1)


@async_test
async def test_first_skips_better_ranks_that_answer_none() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        started, cancelled = asyncio.Event(), asyncio.Event()
        await three(api, b, says(None), says("fast"), forever(started, cancelled))
        answer = await api.ask(Ping(), at=b).first()
        assert answer is not None and (answer.value, answer.rank) == ("fast", 1)
        await asyncio.wait_for(cancelled.wait(), 1)


@async_test
async def test_collect_sorted_by_rank() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")

        async def late(_: Any) -> str | None:
            await asyncio.sleep(0.05)
            return "0"

        await three(api, b, late, says("1"), says(None))
        assert ranked(await api.ask(Ping(), at=b).collect()) == [("0", 0), ("1", 1)]
        async with api.ask(Ping(), at=b) as asking:
            assert await values(asking) == ["1", "0"]  # iteration: arrival order


@async_test
async def test_none_not_yielded() -> None:
    async with core(attach=False) as (api, _):
        api.add_provider("nothing", ping(says(None)))
        c = api.child("c")
        c.add_provider("x", ping(says("x")))
        async with api.ask(Ping()) as asking:
            assert await values(asking) == ["x"]
        assert [a.value for a in await api.ask(Ping()).collect()] == ["x"]
        c.close()
        assert await api.ask(Ping()).first() is None


@async_test
async def test_error_and_timeout_give_no_answer_and_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    async with core(attach=False) as (api, _):
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def boom(_: Any) -> str | None:
            raise RuntimeError("boom")

        api.values.set(PROVIDERS_TIMEOUT, 0.1)
        api.child("boom").add_provider("boom", ping(boom))
        api.child("slow").add_provider("slow", ping(forever(started, cancelled)))
        api.add_provider("ok", ping(says("ok")))
        assert [a.value for a in await api.ask(Ping()).collect()] == ["ok"]
        await asyncio.wait_for(cancelled.wait(), 1)
        messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
        assert any("user:boom" in m for m in messages), messages
        assert any("user:slow" in m for m in messages), messages


@async_test
async def test_misses_report_timeout_error_stale() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        gate, started, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def boom(_: Any) -> str | None:
            raise RuntimeError("boom")

        async def stale(_: Any) -> str | None:
            await gate.wait()
            return "stale"

        async def slow(_: Any) -> str | None:
            await asyncio.sleep(5)
            return "slow"

        refs = {
            "ok": api.add_provider("ok", Hover.answered_by(says("ok"))),
            "none": api.child("n").add_provider("none", Hover.answered_by(says(None))),
            "boom": api.child("b").add_provider("boom", Hover.answered_by(boom)),
            "stale": api.child("s").add_provider("stale", Hover.answered_by(stale)),
            "slow": api.child("t").add_provider("slow", Hover.answered_by(slow)),
        }
        asking = api.ask(Hover(buffer=b), timeout=0.1)
        assert asking.misses == {}
        await asyncio.sleep(0.01)
        edit(b, Position(0, 0), "x")
        gate.set()
        assert [a.value for a in await asking.collect()] == ["ok"]
        assert asking.misses == {refs["none"]: Miss.NONE, refs["boom"]: Miss.ERROR,
                                 refs["stale"]: Miss.STALE, refs["slow"]: Miss.TIMEOUT}

        await three(api, b, says("best"), forever(started, cancelled), says(None))
        asking = api.ask(Ping(), at=b)
        await started.wait()
        await asyncio.sleep(0.01)  # r2 has said None
        assert (answer := await asking.first()) is not None and answer.value == "best"
        assert {p.name: m for p, m in asking.misses.items()} == {"r1": Miss.CANCELLED, "r2": Miss.NONE}


@async_test
async def test_request_types_public() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        assert Ping not in api.request_types()
        c = api.child("c")
        c.add_provider("p", ping(says("x")), Hover.answered_by(says("h")))
        c.in_scope(b).add_provider("q", Fix.answered_by(says("f")))
        assert {Ping, Hover, Fix} <= set(api.request_types())
        assert list(api.request_types("t-ping")) == [Ping]
        assert list(api.request_types("t-nobody")) == []
        c.close()
        assert not {Ping, Hover, Fix} & set(api.request_types())


@async_test
async def test_timeout_override() -> None:
    async with core(attach=False) as (api, _):
        async def slowish(_: Any) -> str | None:
            await asyncio.sleep(0.2)
            return "late"

        api.values.set(PROVIDERS_TIMEOUT, 0.05)
        ref = api.add_provider("slowish", ping(slowish))
        assert await api.ask(Ping()).collect() == []
        assert [a.value for a in await api.ask(Ping(), timeout=2).collect()] == ["late"]
        assert await api.ask_one(ref, Ping()) is None
        assert await api.ask_one(ref, Ping(), timeout=2) == "late"


@async_test
async def test_stale_version_dropped() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        gate = asyncio.Event()
        ref = api.add_provider("gated", Hover.answered_by(gated(gate, "stale")))

        asking = api.ask(Hover(buffer=b))
        one = asyncio.ensure_future(api.ask_one(ref, Hover(buffer=b)))
        await asyncio.sleep(0.01)
        edit(b, Position(0, 0), "x")
        gate.set()
        assert await asking.collect() == []
        assert await one is None


@async_test
async def test_aclose_and_async_with_cancel_handlers() -> None:
    async with core(attach=False) as (api, _):
        started, cancelled = asyncio.Event(), asyncio.Event()
        api.add_provider("forever", ping(forever(started, cancelled)))

        asking = api.ask(Ping())
        await started.wait()
        await asking.aclose()
        await asking.aclose()  # idempotent
        await asyncio.wait_for(cancelled.wait(), 1)
        assert await values(asking) == []

        started.clear()
        cancelled.clear()
        async with api.ask(Ping()):
            await started.wait()
        await asyncio.wait_for(cancelled.wait(), 1)


@pytest.mark.security
@async_test
async def test_handler_runs_as_owner_actor_is_asker_in_span() -> None:
    made: list[Buffer] = []
    apis: dict[str, PluginApi] = {}

    async def answer(_: Any) -> str | None:
        made.append(apis["p"].buffers.create("made"))
        apis["p"].emit(Made(scope=GLOBAL_PATH))
        return "x"

    def activate(papi: PluginApi) -> None:
        apis["p"] = papi
        papi.add_provider("prov", ping(answer))

    async with core(lambda api: api.enable(plugin("p", activate)), attach=False) as (api, _):
        api.profile.start()
        asker = api.child("asker")
        with asker.acting():
            asking = api.ask(Ping())
        assert [a.value for a in await asking.collect()] == ["x"]
        assert [b.owner for b in made] == ["p"]
        assert [r.source for r in logged(api, Made)] == ["user:asker"]
        [span] = named(api, "provider.answer")
        assert span.owner == "user:asker"
        assert {("provider", "prov"), ("request", "t-ping")} <= set(span.attrs)


@async_test
async def test_ask_one_that_provider_only() -> None:
    async with core(attach=False) as (api, _):
        a = api.add_provider("a", ping(says("a")))
        api.child("c").add_provider("b", ping(says("b")))
        none = api.child("n").add_provider("none", ping(says(None)))
        assert await api.ask_one(a, Ping()) == "a"
        assert await api.ask_one(none, Ping()) is None
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="a")}))
        assert await api.ask_one(a, Ping()) is None


@pytest.mark.security
@async_test
async def test_ask_one_hides_labelled_edits() -> None:
    def providers(api: Registrar) -> ProviderRef:
        return api.child("agent", label="Agent").add_provider(
            "agent", ping(says("ping")), Fix.answered_by(says("fix")))

    async with core(attach=False) as (api, _):
        ref = providers(api)
        assert await api.ask_one(ref, Ping()) == "ping"
        assert await api.ask_one(ref, Fix()) is None
    async with core(lambda api: api.values.set(PROVIDERS_LABELLED_EDITS, True), attach=False) as (api, _):
        assert await api.ask_one(providers(api), Fix()) == "fix"


@async_test
async def test_ask_one_gone_or_wrong_request_raises() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        c = api.child("c")
        gone = c.add_provider("gone", ping(says("x")))
        c.close()
        with pytest.raises(ProviderGone):
            await api.ask_one(gone, Ping())
        pinger = api.add_provider("pinger", ping(says("x")))
        with pytest.raises(TypeError):
            await api.ask_one(pinger, Hover(buffer=b))
        with pytest.raises(TypeError):
            await api.ask_one(pinger, LoudPing())


@async_test
async def test_providers_changed_on_add_and_withdraw() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        c = api.child("c")
        ref = c.in_scope(b).add_provider("p", ping(says("x")))
        c.close()
        events = [r.event for r in logged(api, ProvidersChanged)]
        assert [(e.provider, e.added, e.scope) for e in events] == [(ref, True, b.scope_path), (ref, False, b.scope_path)]


@async_test
async def test_describe_providers_reports_exclusions() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        near = api.in_scope(b).add_provider("near", Fix.answered_by(says("near")))
        closer = api.child("c").in_scope(b).add_provider("lsp", Fix.answered_by(says("lsp-b")))
        farther = api.add_provider("lsp", Fix.answered_by(says("lsp-g")))
        off = api.add_provider("off", Fix.answered_by(says("off")))
        agent = api.child("agent", label="Agent").add_provider("agent", Fix.answered_by(says("agent")))
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="off")}))

        infos = {i.provider: i for i in api.describe_providers(Fix, b)}
        assert set(infos) == {near, closer, farther, off, agent}
        assert (infos[near].rank, infos[near].excluded, infos[near].by) == (0, None, None)
        assert (infos[closer].rank, infos[closer].excluded) == (1, None)
        assert (infos[farther].rank, infos[farther].excluded, infos[farther].by) == (
            None, Excluded.SHADOWED, closer.provenance)
        disabled_by = infos[off].by
        assert (infos[off].rank, infos[off].excluded) == (None, Excluded.DISABLED)
        assert disabled_by is not None and (disabled_by.source, disabled_by.scope) == ("user", GLOBAL)
        assert (infos[agent].rank, infos[agent].excluded) == (None, Excluded.LABELLED_EDITS)
        assert infos[agent].by == api.settings.resolve(PROVIDERS_LABELLED_EDITS).provenance

        ranked_infos = [i.provider for i in api.describe_providers(Fix, b) if i.rank is not None]
        async with api.ask(Fix(), at=b) as asking:
            assert ranked_infos == list(asking.providers)


@async_test
async def test_add_provider_validation() -> None:
    class Plain(Request[str]):  # not itself a dataclass
        name: ClassVar[str] = "t-plain"

    @dataclass(frozen=True, kw_only=True)
    class Nameless(Request[str]):
        pass

    async with core(attach=False) as (api, _):
        for bad in ("", "-x", "has space", "x" * 49):
            with pytest.raises(ValueError):
                api.add_provider(bad, ping(says("x")))
        with pytest.raises(ValueError):
            api.add_provider("none")
        with pytest.raises(ValueError):
            api.add_provider("twice", ping(says("a")), ping(says("b")))
        for request in (Plain, Nameless):
            with pytest.raises(TypeError):
                api.add_provider("typed", request.answered_by(says("x")))
        ref = api.add_provider("fine", ping(says("x")))
        assert isinstance(ref, ProviderRef) and ref.requests == frozenset({Ping})
        assert isinstance(Answer("x", ref, 0), Answer)


@async_test
async def test_describe_providers_command_shows_rank_and_exclusions() -> None:
    async with core() as (api, _):
        api.add_provider("lsp", ping(says("old")))
        api.child("c").add_provider("lsp", ping(says("new")))
        api.child("d").add_provider("off", ping(says("off")))
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="off")}))
        body = await api.commands.run("providers-describe", request="t-ping")
        rows = [line for line in body.splitlines()[1:] if line.strip()]
        assert rows[0].split()[:2] == ["0", "lsp"]
        assert sorted(r.split()[:2] + [r.split("  ")[-1]] for r in rows[1:]) == [
            ["-", "lsp", "shadowed by user:c at global"], ["-", "off", "disabled by user at global"]]
        with pytest.raises(ValueError):
            await api.commands.run("providers-describe", request="t-nobody")
        with pytest.raises(Unattended):  # it asks which Request, so a key can run it
            await api.commands.run("providers-describe", unattended=True)


# --- a Buffer's effective Workspace ------------------------------------------------------


def local(path: Path) -> Location:
    return Location.parse(path.as_uri())


async def adopted(api: PluginApi, tmp_path: Path) -> tuple[Buffer, Buffer]:
    """``ws/src/a.py`` in a Workspace, and ``lib/x.py``, in none, opened from it."""
    a = await api.buffers.open(file(workspace(tmp_path), "src/a.py"))
    return a, await api.buffers.open(file(tmp_path, "lib/x.py"), context=a)


def everywhere(api: PluginApi, tmp_path: Path, b: Buffer) -> None:
    """A Provider of Ping and Hover at each kind of place on ``b``'s path."""
    for name, where in (("own", local(tmp_path / "lib")), ("shared", local(tmp_path)),
                        ("via", local(tmp_path / "ws" / "src")), ("root", local(tmp_path / "ws"))):
        api.in_scope(where).add_provider(name, ping(says(name)), Hover.answered_by(says(name)))
    api.in_scope(b.type).add_provider("typed", ping(says("typed")))
    api.add_provider("global", ping(says("global")))


@async_test
async def test_an_adopted_buffer_asks_its_via_directories_after_its_own(tmp_path: Path) -> None:
    """Own directories first (one shared with ``via`` stays there), then
    ``via``'s, then the Buffer Type, then GLOBAL."""
    async with core(attach=False) as (api, _):
        _, b = await adopted(api, tmp_path)
        everywhere(api, tmp_path, b)
        assert await asked(api, Ping(), at=b) == ["own", "shared", "via", "root", "typed", "global"]


@async_test
async def test_a_provider_at_the_via_root_answers_an_adopted_buffers_request(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        _, b = await adopted(api, tmp_path)
        api.in_scope(local(tmp_path / "ws")).add_provider("root", Hover.answered_by(says("from the root")))
        async with api.ask(Hover(buffer=b)) as asking:  # at None: the request's Buffer
            assert await values(asking) == ["from the root"]
        [ref] = [i.provider for i in api.describe_providers(Hover, b)]
        assert await api.ask_one(ref, Hover(buffer=b)) == "from the root"


@async_test
async def test_describe_providers_agrees_with_ask_for_buffers_and_views(tmp_path: Path) -> None:
    async with core() as (api, _):
        _, b = await adopted(api, tmp_path)
        everywhere(api, tmp_path, b)
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="shared")}))
        v = view(api)
        v.show(b)
        for target in (b, v):
            described = [i.provider.name for i in api.describe_providers(Ping, target) if i.rank is not None]
            assert described == await asked(api, Ping(), at=target) == ["own", "via", "root", "typed", "global"]


@async_test
async def test_an_own_or_unbound_buffers_path_is_unchanged(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        a, _ = await adopted(api, tmp_path)
        loose = await api.buffers.open(file(tmp_path, "lib/y.py"))  # no context: no Workspace
        assert loose.workspace_binding is None
        everywhere(api, tmp_path, loose)
        assert await asked(api, Ping(), at=a) == ["via", "root", "shared", "typed", "global"]
        assert await asked(api, Ping(), at=loose) == ["own", "shared", "typed", "global"]


@async_test
async def test_a_chosen_workspace_adds_its_root(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        loose = await api.buffers.open(file(tmp_path, "lib/y.py"))
        other = tmp_path / "other"
        (other / ".git").mkdir(parents=True)
        api.buffers.set_workspace(loose, Workspace(local(other)))
        api.in_scope(local(other)).add_provider("chosen", ping(says("chosen")))
        assert await asked(api, Ping(), at=loose) == ["chosen"]
