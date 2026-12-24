"""Which Scope wins (config/scope.py): the narrowest member decides, then the
Scope with more members."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, Scope
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import CURSOR_SHAPE
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.events import BufferChanged
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.runtime.provider import Request
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.ui.keymap import Bound, KeyBind, Lost, parse_keys
from kelpye.interfaces.ui.view_type import INPUT, ViewType
from tests.unit.interfaces.harness import (
    INSERT,
    MODAL,
    NORMAL,
    async_test,
    cmd,
    core,
    edit,
    register_types,
    view,
)
from tests.unit.interfaces.ui.ui_helpers import client

CODE = BufferType("t-code", "Code", parent=TEXT)
WALK = Activity("walk", "Walk")
REVIEW = ViewType("review")
SIZE: Setting[int] = Setting("t.size", int, 0, "A size.", read_at="view")


def setup(api: UserApi) -> None:
    register_types(api, NORMAL, INSERT, REVIEW)
    api.register_buffer_type(CODE)
    api.register_activity(WALK)
    api.declare_setting(SIZE)


@async_test
async def test_keys_and_values_follow_one_order() -> None:
    async with core(setup) as (api, _):
        v = client(api).layout.open(api.buffers.create("a", type=CODE))
        v.enter(NORMAL)
        api.begin(WALK)
        order: list[Scope] = [v.scope & NORMAL, v.scope, CODE & NORMAL, CODE, TEXT & NORMAL, TEXT, WALK, NORMAL, MODAL, GLOBAL]
        for scope in reversed(order):
            api.in_scope(scope).keymap.bind(KeyBind("x", cmd("t-x")))
        found = api.keys.explain(parse_keys("x"), v)
        assert [c.binding.scope for c in found] == order
        assert [c.lost for c in found] == [None, *[Lost.WIDER_SCOPE] * (len(order) - 1)]
        for i, scope in enumerate(s for s in reversed(order) if s != WALK):  # values can't be set at an Activity
            api.in_scope(scope).values.set(SIZE, i)
            assert api.settings.get(SIZE, v) == i


@async_test
async def test_a_joined_scope_holds_only_where_every_member_does() -> None:
    async with core(setup) as (api, _):
        api.in_scope(CODE & NORMAL).keymap.bind(KeyBind("x", cmd("t-both")))
        v = client(api).layout.open(api.buffers.create("a", type=CODE))
        other = client(api).layout.open(api.buffers.create("b"))
        got = []
        for at, t in ((v, NORMAL), (v, INSERT), (other, NORMAL)):
            at.enter(t)
            got.append(isinstance(api.keys.resolve(parse_keys("x"), at), Bound))
        assert got == [True, False, False]


@async_test
async def test_the_family_entered_last_wins_and_the_other_is_told_why() -> None:
    async with core(setup) as (api, _):
        api.in_scope(NORMAL).keymap.bind(KeyBind("x", cmd("t-normal")))
        api.in_scope(REVIEW).keymap.bind(KeyBind("x", cmd("t-review")))
        v = view(api)

        def stack() -> list[tuple[str, Lost | None]]:
            return [(c.binding.command, c.lost) for c in api.keys.explain(parse_keys("x"), v) if isinstance(c.binding, Bound)]

        v.enter(NORMAL)
        v.enter(REVIEW)
        assert stack() == [("t-review", None), ("t-normal", Lost.EARLIER_FAMILY)]
        v.leave(INPUT)
        v.enter(NORMAL)
        assert stack() == [("t-normal", None), ("t-review", Lost.EARLIER_FAMILY)]


# --- | -----------------------------------------------------------------------------------------


@async_test
async def test_or_contributes_at_each_scope_under_its_own_name() -> None:
    async with core(setup) as (api, _):
        either = api.in_scope(NORMAL | INSERT)
        either.keymap.bind(KeyBind("x", cmd("t-x")))
        either.values.set(CURSOR_SHAPE, "underline")
        v = view(api)
        for t in (NORMAL, INSERT):
            v.enter(t)
            bound = api.keys.resolve(parse_keys("x"), v)
            assert isinstance(bound, Bound) and bound.scope == t
            assert api.settings.resolve(CURSOR_SHAPE, v).provenance.scope == t
        v.leave(INPUT)
        assert not isinstance(api.keys.resolve(parse_keys("x"), v), Bound)


@async_test
async def test_or_goes_on_at_what_is_open() -> None:
    async with core(setup) as (api, _):
        layout, kept = client(api).layout, view(api)
        closed = layout.open(api.buffers.create("b"))
        either = api.in_scope(kept.scope | closed.scope)
        layout.close(closed)
        either.values.set(SIZE, 3)
        either.keymap.bind(KeyBind("x", cmd("t-x")))
        either.subscribe(BufferChanged, lambda r: None)
        assert either.scopes == (kept.scope,) and api.settings.get(SIZE, kept) == 3
        only = api.in_scope(kept.scope).in_scope(kept.scope)
        layout.open(api.buffers.create("c"))
        layout.close(kept)
        for _ in range(2):  # refused every time: nothing half-made stays
            with pytest.raises(ValueError):
                only.keymap.bind(KeyBind("x", cmd("t-x")))


@dataclass(frozen=True, kw_only=True)
class Ping(Request[str]):
    name: ClassVar[str] = "t-ping"


@async_test
async def test_services_and_providers_refuse_a_view_type() -> None:
    class Thing(ABC):
        @abstractmethod
        def name(self) -> str: ...

    class Named(Thing):
        def name(self) -> str:
            return "named"

    async def answer(_: Any) -> str | None:
        return None

    async with core(setup) as (api, _):
        for scope in (NORMAL, TEXT & NORMAL, TEXT | NORMAL):
            with pytest.raises(ValueError):
                api.in_scope(scope).provide(Thing, Named())
        with pytest.raises(ValueError, match="View Type"):
            api.in_scope(TEXT & NORMAL).add_provider("t", Ping.answered_by(answer))
        with pytest.raises(ValueError, match="one Scope"):
            api.in_scope(TEXT | CODE).add_provider("t", Ping.answered_by(answer))
        with pytest.raises(ServiceUnavailable):
            api.service(Thing, at=TEXT)  # not provided at TEXT either


@async_test
async def test_a_subscription_at_overlapping_scopes_runs_once() -> None:
    async with core(setup) as (api, _):
        seen: list[int] = []
        api.in_scope(CODE | TEXT).subscribe(BufferChanged, lambda r: seen.append(1))
        edit(api.buffers.create("a", type=CODE), Position(0, 0), "x")
        await api.commands.run("keys-show", view=view(api), prefix="")
        assert seen == [1]
