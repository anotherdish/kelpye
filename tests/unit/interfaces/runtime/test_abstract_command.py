"""Abstract Commands: declarations, their implementations, and what binds them."""

from __future__ import annotations

from collections.abc import Callable
from types import MappingProxyType
from typing import Annotated, Any, Literal

import pytest

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.runtime.agent_permissions import Glob, PermissionKey
from kelpye.interfaces.runtime.command import Ask, CommandContext, PendingArg, command
from kelpye.interfaces.runtime.declaration import ASKED, AbstractCommand, abstract_command, implements
from kelpye.interfaces.runtime.plugin import Plugin, UserApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing import EditingPlugin
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.runtime.test_plugin import plugin


@abstract_command("t-step", label="next")
def t_step(count: int = 1, side: Literal["left", "right"] = "right") -> str:
    """Next."""
    ...


@abstract_command("t-open")
def t_open(path: str = ASKED) -> str:
    """Open."""
    ...


@abstract_command("t-step")
def other_step(count: int = 1) -> str:
    """Another Command of the same name."""
    ...


def impl(result: str) -> Any:
    @implements(t_step)
    def fn(ctx: CommandContext, count: Annotated[int, PendingArg()], side: Literal["left", "right"]) -> str:
        return f"{result} {count} {side}"

    return fn


def implementer(name: str) -> type[Plugin]:
    return plugin(name, lambda api: api.register_command(impl(name)))


# --- implementations -------------------------------------------------------------------


@async_test
async def test_the_plugin_enabled_last_wins_and_unloading_restores() -> None:
    a, b = implementer("a"), implementer("b")

    def setup(api: UserApi) -> None:
        api.enable(a)
        api.enable(b)

    async with core(setup, attach=False) as (api, _):
        assert await api.commands.run(t_step.with_args(count=3)) == "b 3 right"
        assert await api.commands.run("t-step", side="left") == "b 1 left"
        spec = api.commands.get("t-step")
        assert spec is not None and (spec.doc, spec.label) == ("Next.", "next")
        assert spec.shadows is not None and spec.shadows.provenance.source == "a"
        assert spec.declared_at == t_step.defined_at and spec.declared_at != spec.defined_at
        api.disable(b)
        assert await api.commands.run(t_step) == "a 1 right"
        api.disable(a)
        with pytest.raises(KeyError, match="no enabled Plugin implements it"):
            await api.commands.run(t_step)


@async_test
async def test_the_users_implementation_wins_over_plugins_enabled_after_it() -> None:
    def setup(api: UserApi) -> None:
        api.register_command(impl("mine"))
        api.enable(implementer("a"))

    async with core(setup, attach=False) as (api, _):
        assert await api.commands.run(t_step) == "mine 1 right"


@async_test
async def test_a_bound_method_implements() -> None:
    class Service:
        def open(self, path: Annotated[str, Ask("Open: ")]) -> str:
            return path

    async with core(lambda api: api.register_command(implements(t_open)(Service().open)), attach=False) as (api, _):
        assert await api.commands.run(t_open.with_args(path="x")) == "x"


def missing_ask(path: str) -> str: ...
def missing_parameter() -> str: ...
def wrong_type(path: Annotated[int, Ask("p")]) -> str: ...
def undeclared(count: int, side: Literal["left", "right"], extra: int = 1) -> str: ...
def other_default(side: Literal["left", "right"], count: int = 2) -> str: ...
def undeclared_ask(side: Literal["left", "right"], count: Annotated[int, Ask("n")]) -> str: ...


@pytest.mark.parametrize(("declaration", "fn", "message"), [
    (t_open, missing_ask, "ASKED and has no Ask"),
    (t_open, missing_parameter, "'path' is missing"),
    (t_open, wrong_type, "'path' is <class 'int'>"),
    (t_step, undeclared, "'extra' isn't declared"),
    (t_step, other_default, "defaults to 2"),
    (t_step, undeclared_ask, "has an Ask but"),
])
@async_test
async def test_an_implementation_must_fit_its_declaration(
    declaration: AbstractCommand[..., Any], fn: Callable[..., Any], message: str) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError, match=message):
            api.register_command(implements(declaration)(fn))


# --- names -----------------------------------------------------------------------------


@async_test
async def test_a_name_belongs_to_one_declaration() -> None:
    @command("t-step")
    def plain() -> None: ...

    @implements(other_step)
    def other(count: int) -> str:
        return ""

    async with core(lambda api: api.register_command(impl("a")), attach=False) as (api, _):
        for fn in (plain, other):
            with pytest.raises(ValueError, match="already a Command of user"):
                api.register_command(fn)
        with pytest.raises(KeyError):
            await api.commands.run(other_step)


@async_test
async def test_a_plain_command_is_redefined_only_by_its_owner() -> None:
    def plain(result: str) -> Any:
        @command("t-plain")
        def fn() -> str:
            return result

        return fn

    async with core(lambda api: api.register_command(plain("first")), attach=False) as (api, _):
        api.register_command(plain("second"))
        assert await api.commands.run("t-plain") == "second"
        with pytest.raises(ValueError, match="only an @abstract_command can be overridden"):
            api.enable(plugin("p", lambda papi: papi.register_command(plain("theirs"))))
        assert await api.commands.run("t-plain") == "second"


# --- Agent Permissions -----------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("key", [t_step, Glob("t-st*")])
@async_test
async def test_an_overriding_plugin_cant_offer_a_policy_for_the_command(key: PermissionKey) -> None:
    owner, rival = implementer("owner"), implementer("rival")
    for cls in (owner, rival):
        cls.agent_permissions = MappingProxyType({key: "allow"})
    rival.__module__ = "t_rival"  # another package than the declaration's

    async with core(lambda api: api.enable(owner), attach=False) as (api, _):
        with pytest.raises(ValueError, match="agent_permissions"):
            api.enable(rival)
        assert await api.commands.run(t_step) == "owner 1 right"


# --- binds -----------------------------------------------------------------------------


def test_wrong_arguments_raise_where_they_are_given() -> None:
    wrong: list[Callable[[], object]] = [
        lambda: t_step.with_args(nope=1),  # type: ignore
        lambda: t_step.with_args(count="2"),  # type: ignore
        lambda: t_step.with_args(count=True),
        lambda: t_step.with_args(side="up"),  # type: ignore
    ]
    for call in wrong:
        with pytest.raises(TypeError):
            call()


@async_test
async def test_a_bind_runs_the_implementation_with_its_arguments() -> None:
    ran: list[tuple[int, str]] = []

    @implements(t_step)
    def fn(count: int, side: Literal["left", "right"]) -> str:
        ran.append((count, side))
        return ""

    def setup(api: UserApi) -> None:
        api.register_command(fn)
        api.keymap.bind(KeyBind("C-t", t_step), KeyBind("C-y", t_step.with_args(2, side="left")))

    async with core(setup) as (api, d):
        assert d is not None
        await d.press("C-t")
        await d.press("C-y")
        assert ran == [(1, "right"), (2, "left")]
        assert len(api.keys.where_is(t_step, view(api))) == 2


@async_test
async def test_a_bind_nothing_implements_is_warned_about_and_reported_when_pressed() -> None:
    async with core(lambda api: api.keymap.bind(KeyBind("C-t", t_step))) as (api, d):
        assert d is not None
        warned = [str(n.body) for n in api.notifications.history()]
        assert any("runs t-step, which no enabled Plugin provides, declared at" in w for w in warned), warned
        await d.press("C-t")
        assert "no enabled Plugin provides t-step" in d.echo()


@async_test
async def test_command_describe_says_where_it_is_declared_implemented_and_bound() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EditingPlugin)
        api.enable(implementer("a"))
        api.keymap.bind(KeyBind("C-t", t_step))

    async with core(setup) as (api, _):
        [site] = api.keys.binds(t_step)
        assert (site.owner, site.group, site.scope) == ("user", None, GLOBAL)
        body = await api.commands.run("command-describe", view=view(api), name="t-step")
        spec = api.commands.get("t-step")
        assert spec is not None
        assert f"Declared at {t_step.defined_at}\nImplemented at {spec.defined_at}" in body
        assert "Bound at:\n  C-t at global scope — user" in body


@async_test
async def test_an_older_copy_of_a_declaration_still_names_the_command() -> None:
    copy = abstract_command("t-step", label="next")(t_step.fn)  # what a Reload's import makes
    assert copy is not t_step and copy == t_step
    async with core(lambda api: api.register_command(impl("a")), attach=False) as (api, _):
        assert await api.commands.run(copy) == "a 1 right"


@async_test
async def test_a_submitted_call_may_hold_arguments_a_binding_cannot() -> None:
    @abstract_command("t-count")
    def t_count(paths: list[str]) -> int:
        """Count."""
        ...

    @implements(t_count)
    def count(paths: list[str]) -> int:
        return len(paths)

    async with core(lambda api: api.register_command(count)) as (api, _):
        client = api.active_client()
        assert client is not None
        assert await (await client.submit(t_count.with_args(paths=["a", "b"]))) == 2
        with pytest.raises(ValueError, match="isn't a str, int or bool"):
            KeyBind("a", t_count.with_args(paths=["a"]))
