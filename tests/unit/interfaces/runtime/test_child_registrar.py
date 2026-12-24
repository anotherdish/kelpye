"""Interface contract for sub-owners: ``Registrar.child``, ``ChildRegistrar``
and Owner Labels (runtime/extension.py).
"""

from __future__ import annotations

import asyncio
import base64
import itertools
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import CommandInvoked, Event
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import Frame
from kelpye.interfaces.ui.embed import Image
from kelpye.interfaces.ui.keymap import KeyBind, Unbound, parse_keys
from kelpye.interfaces.ui.view import AtCorner, Corner
from tests.unit.interfaces.harness import (
    Driver,
    async_test,
    cmd,
    core,
    logged,
    register,
)

SIZE = Setting("t.size", int, 1, "A test Setting.", read_at="view")
LABEL = "Agent"
PNG = Image(
    base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg=="
    ),
    "image/png",
    "a dot",
)


@dataclass(frozen=True, kw_only=True)
class Ping(Event):
    n: int = 0


def declare(api: UserApi) -> None:
    api.declare_setting(SIZE)


async def until(cond: Callable[[], bool], timeout: float = 2.0) -> None:
    """Wait for ``cond`` to hold, for state that changes outside the input loop."""
    async with asyncio.timeout(timeout):
        while not cond():
            await asyncio.sleep(0.01)


_step = itertools.count()


async def drained(api: PluginApi, fn: Callable[[], Any]) -> Any:
    return await api.commands.run(register(api, lambda: fn(), f"t-step-{next(_step)}"))


# --- names and lifetime ----------------------------------------------------------


@async_test
async def test_child_owner_is_parent_colon_name() -> None:
    async with core(attach=False) as (api, _):
        c = api.child("agent-1")
        assert c.owner == "user:agent-1"
        assert c.scopes == (GLOBAL,)
        assert c.child("tool").owner == "user:agent-1:tool"


@pytest.mark.parametrize("name", ["", "Agent", "a b", "a:b", "a.b", "a_b", "a/b"])
@async_test
async def test_child_name_must_match_pattern(name: str) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.child(name)


@async_test
async def test_child_name_in_use_raises_until_closed() -> None:
    async with core(attach=False) as (api, _):
        c = api.child("c")
        with pytest.raises(ValueError):
            api.child("c")
        c.close()
        assert api.child("c").owner == "user:c"


@async_test
async def test_close_twice_does_nothing() -> None:
    async with core(attach=False) as (api, _):
        c = api.child("c")
        c.close()
        c.close()


@async_test
async def test_acting_makes_child_the_source_and_owner() -> None:
    async with core(attach=False) as (api, _):
        c = api.child("c")
        name = register(api, lambda: None, "t-noop").name
        with c.acting():
            api.emit(Ping(scope=GLOBAL_PATH, n=1))
            b = api.buffers.create("b")
            await api.commands.run(name)
        assert b.owner == "user:c"
        assert [r.source for r in logged(api, Ping)] == ["user:c"]
        [invoked] = [r for r in logged(api, CommandInvoked) if r.event.command == name]
        assert invoked.source == "user:c"


@async_test
async def test_acting_covers_tasks_started_inside() -> None:
    async with core(attach=False) as (api, _):
        c = api.child("c")
        made: list[Any] = []

        async def later() -> None:
            await asyncio.sleep(0)
            made.append(api.buffers.create("later"))

        with c.acting():
            task = asyncio.create_task(later())
        await task
        assert made[0].owner == "user:c"


@async_test
async def test_parent_spawn_task_inside_acting_keeps_the_child_as_source() -> None:
    # Provenance: a task the parent starts on the child's behalf belongs to
    # the parent (it outlives the child) but is attributed to the child.
    async with core(attach=False) as (api, _):
        c = api.child("c")
        done = asyncio.Event()

        async def later() -> None:
            await asyncio.sleep(0)
            api.emit(Ping(scope=GLOBAL_PATH, n=2))
            done.set()

        with c.acting():
            api.spawn_task(later(), name="later")
        await done.wait()
        assert [r.source for r in logged(api, Ping)] == ["user:c"]


@async_test
async def test_close_removes_everything_the_child_registered_or_created() -> None:
    async with core(declare) as (api, driver):
        assert driver is not None
        client = api.active_client()
        assert client is not None
        c = api.child("c")
        heard: list[Ping] = []
        c.subscribe(Ping, lambda r: heard.append(r.event))
        c.keymap.bind(KeyBind("C-c a", cmd("t-a")))
        c.values.set(SIZE, 9)
        with c.acting():
            b = api.buffers.create("b")
            tree_view = client.layout.open(b, focus=False)
            float_view = client.layout.float(
                b, AtCorner(Corner.TOP_RIGHT), max_width=10, max_height=3
            )
        g = c.child("g")
        with g.acting():
            grandchild_buffer = api.buffers.create("g")

        c.close()

        await drained(api, lambda: api.emit(Ping(scope=GLOBAL_PATH)))
        assert heard == []
        assert isinstance(api.keys.resolve(parse_keys("C-c a"), None), Unbound)
        assert api.settings.get(SIZE) == 1
        assert api.buffers.get(b.id) is None
        assert api.buffers.get(grandchild_buffer.id) is None
        assert api.view(tree_view.id) is None
        assert api.view(float_view.id) is None
        assert tree_view not in client.layout.views()
        assert float_view not in client.layout.floats()


@async_test
async def test_close_ends_transient_keymaps() -> None:
    async with core() as (api, _):
        client = api.active_client()
        assert client is not None
        ended: list[str] = []
        c = api.child("c")
        with c.acting():
            client.keyboard.transient(KeyBind("a", cmd("t-a")), on_end=ended.append)
        c.close()
        assert ended == ["owner-gone"]


@async_test
async def test_child_goes_away_with_its_parent() -> None:
    made: dict[str, Any] = {}

    class P(Plugin):
        name: ClassVar[str] = "p"

        def activate(self, api: PluginApi) -> None:
            with api.child("c").acting():
                made["b"] = api.buffers.create("b")

    async with core(lambda api: api.enable(P), attach=False) as (api, _):
        assert made["b"].owner == "p:c"
        api.disable(P)
        assert api.buffers.get(made["b"].id) is None


# --- Owner Labels ---------------------------------------------------------------------
#
# A label is provenance, not a limit: the core draws it on what a labelled
# owner shows, and a labelled owner can do what any other owner can. What
# limits an agent belongs to the core-owned Agent Session (runtime/agent.py),
# not to its label.


def _echo(driver: Driver) -> str:
    return driver.echo() if isinstance(driver.frame, Frame) else ""


async def _says(api: UserApi, driver: Driver, registrar: Any, text: str) -> None:
    """``registrar`` acting shows ``text``; it is drawn after ``[LABEL]``."""
    with registrar.acting():
        _client(api).notify(text)
    await until(lambda: text in _echo(driver))
    echo = _echo(driver)
    assert echo.index(f"[{LABEL}]") < echo.index(text)


@async_test
async def test_grandchild_inherits_label() -> None:
    async with core() as (api, driver):
        assert driver is not None
        await _says(api, driver, api.child("agent", label=LABEL).child("tool"), "from the tool")


@async_test
async def test_at_keeps_label() -> None:
    async with core() as (api, driver):
        assert driver is not None
        b = api.buffers.create("b")
        agent = api.child("agent", label=LABEL)
        await _says(api, driver, agent.in_scope(b).child("tool"), "at a Buffer")


@async_test
async def test_labelled_message_is_prefixed_with_label() -> None:
    async with core() as (api, driver):
        assert driver is not None
        await _says(api, driver, api.child("agent", label=LABEL), "All done")


def _client(api: UserApi) -> Any:
    client = api.active_client()
    assert client is not None
    return client


type Power = Callable[[UserApi], Awaitable[None]]


async def _focus(api: UserApi) -> None:
    opened = _client(api).layout.open(api.buffers.create("x"))
    assert _client(api).layout.active == opened


async def _settings(api: UserApi) -> None:
    api.values.set(SIZE, 3)
    assert api.settings.get(SIZE) == 3


async def _provide(api: UserApi) -> None:
    class X(ABC):
        @abstractmethod
        def f(self) -> None: ...

    class Impl(X):
        def f(self) -> None: ...

    impl = Impl()
    api.provide(X, impl)
    assert api.service(X) is impl


async def _clipboard(api: UserApi) -> None:
    _client(api).set_clipboard("text")


POWERS: dict[str, Power] = {
    "focus": _focus,
    "settings": _settings,
    "provide": _provide,
    "clipboard": _clipboard,
}


@pytest.mark.parametrize("power", POWERS.values(), ids=POWERS.keys())
@async_test
async def test_a_label_grants_the_same_powers(power: Power) -> None:
    """A label adds no limits; an Agent Session's are its own (runtime/agent.py)."""
    async with core(declare) as (api, _):
        with api.child("agent", label=LABEL).acting():
            await power(api)
