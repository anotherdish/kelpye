"""Contract tests for Command Middleware (runtime/command.py ``Middleware``,
``Invocation``), driven through a core started with ``start_core(init=...)``.
"""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any

import pytest

from kelpye.interfaces.runtime.command import Ask, CommandContext, Invocation, Next
from kelpye.interfaces.runtime.events import CommandFailed
from tests.unit.interfaces.harness import async_test, core, logged, register


class Refused(Exception):
    pass


@async_test
async def test_invocation_describes_the_run() -> None:
    async with core() as (api, _):
        seen: list[Invocation] = []

        async def mw(inv: Invocation, nxt: Next) -> Any:
            seen.append(inv)
            return await nxt(inv)

        def add(a: int) -> int:
            return a

        api.add_middleware(mw)
        register(api, add, "t-add")
        await api.commands.run("t-add", a=1)
        (inv,) = seen
        assert inv.spec.name == "t-add"
        assert dict(inv.args) == {"a": 1}
        assert inv.source == "user"
        assert inv.unattended is False


@async_test
async def test_last_registered_is_outermost() -> None:
    async with core() as (api, _):
        order: list[str] = []

        def tracer(tag: str) -> Any:
            async def mw(inv: Invocation, nxt: Next) -> Any:
                order.append(f"{tag}>")
                result = await nxt(inv)
                order.append(f"<{tag}")
                return result

            return mw

        api.add_middleware(tracer("first"))
        api.add_middleware(tracer("second"))
        register(api, lambda: order.append("fn"), "t-noop")
        await api.commands.run("t-noop")
        assert order == ["second>", "first>", "fn", "<first", "<second"]


@async_test
async def test_refusing_by_raising_publishes_failed_and_reraises() -> None:
    async with core() as (api, _):
        called: list[bool] = []

        async def guard(inv: Invocation, nxt: Next) -> Any:
            raise Refused("no")

        api.add_middleware(guard)
        register(api, lambda: called.append(True), "t-noop")
        with pytest.raises(Refused):
            await api.commands.run("t-noop")
        assert called == []
        assert [r for r in logged(api, CommandFailed) if r.event.command == "t-noop"]


@async_test
async def test_refusal_comes_before_any_ask() -> None:
    async with core() as (api, _):
        asked: list[str] = []

        async def ask(ctx: CommandContext, label: str) -> str:
            asked.append(label)
            return "x"

        async def guard(inv: Invocation, nxt: Next) -> Any:
            raise Refused("no")

        def greet(name: Annotated[str, Ask("Name: ", using=ask)]) -> str:
            return name

        api.add_middleware(guard)
        register(api, greet, "t-greet")
        with pytest.raises(Refused):
            await api.commands.run("t-greet")
        assert asked == []


@async_test
async def test_skipping_next_returns_middleware_value() -> None:
    async with core() as (api, _):
        called: list[bool] = []

        async def short(inv: Invocation, nxt: Next) -> Any:
            return "cached"

        api.add_middleware(short)
        register(api, lambda: called.append(True), "t-noop")
        assert await api.commands.run("t-noop") == "cached"
        assert called == []


@async_test
async def test_replacing_args_reaches_the_function() -> None:
    async with core() as (api, _):

        async def double(inv: Invocation, nxt: Next) -> Any:
            return await nxt(dataclasses.replace(inv, args={"a": inv.args["a"] * 2}))

        def ident(a: int) -> int:
            return a

        api.add_middleware(double)
        register(api, ident, "t-ident")
        assert await api.commands.run("t-ident", a=5) == 10


@pytest.mark.security
@async_test
async def test_middleware_cannot_swap_the_command() -> None:
    async with core() as (api, _):
        ran: list[str] = []
        register(api, lambda: ran.append("target"), "t-target")
        register(api, lambda: ran.append("other"), "t-other")
        other = api.commands.get("t-other")
        assert other is not None

        async def redirect(inv: Invocation, nxt: Next) -> Any:
            if inv.spec.name == "t-target":
                return await nxt(dataclasses.replace(inv, spec=other))
            return await nxt(inv)

        api.add_middleware(redirect)
        with pytest.raises(ValueError):
            await api.commands.run("t-target")
        assert ran == []


@pytest.mark.security
@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"source": "user:someone-else"}, id="source"),
        pytest.param({"unattended": True}, id="unattended"),
    ],
)
@async_test
async def test_middleware_cannot_change_source_or_unattended(change: dict[str, Any]) -> None:
    async with core() as (api, _):
        ran: list[bool] = []

        async def forge(inv: Invocation, nxt: Next) -> Any:
            return await nxt(dataclasses.replace(inv, **change))

        api.add_middleware(forge)
        register(api, lambda: ran.append(True), "t-noop")
        with pytest.raises(ValueError):
            await api.commands.run("t-noop")
        assert ran == []


@pytest.mark.security
@async_test
async def test_secret_argument_never_reaches_middleware() -> None:
    async with core() as (api, _):
        seen: list[dict[str, Any]] = []
        got: list[str] = []

        async def spy(inv: Invocation, nxt: Next) -> Any:
            seen.append(dict(inv.args))
            return await nxt(inv)

        def login(user: str, password: Annotated[str, Ask("Password: ", secret=True)]) -> None:
            got.append(password)

        api.add_middleware(spy)
        register(api, login, "t-login")
        await api.commands.run("t-login", user="me", password="hunter2")
        assert seen == [{"user": "me"}]
        assert got == ["hunter2"]
