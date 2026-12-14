"""Helpers shared by the ui contract tests (on top of ``harness``)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from kelpye.interfaces.config.scope import ScopeKind, ScopeRef
from kelpye.interfaces.runtime.command import ClientContext, CommandContext, command
from kelpye.interfaces.runtime.extension import ChildRegistrar, Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.view import View


async def until(pred: Callable[[], bool], *, timeout: float = 5.0) -> None:
    """Wait until ``pred()`` is true, letting the core's loop run."""

    async def poll() -> None:
        while not pred():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(poll(), timeout)


def client(api: PluginApi) -> ClientContext:
    c = api.active_client()
    assert c is not None, "no Client attached"
    return c


def agent(api: PluginApi, name: str = "agent", label: str = "Agent") -> ChildRegistrar:
    """A labelled owner, as an Agent Session would use (ADR 0009)."""
    return api.child(name, label=label)


def at_view(registrar: Registrar, view: View) -> Registrar:
    return registrar.at(ScopeRef(ScopeKind.VIEW, view.id))


def recorder(api: PluginApi, name: str) -> list[CommandContext]:
    """Register a command ``name`` that records each run's context."""
    runs: list[CommandContext] = []

    @command(name)
    def fn(ctx: CommandContext) -> None:
        runs.append(ctx)

    api.register_command(fn)
    return runs


def asking[T](
    api: PluginApi, ask: Callable[[CommandContext], Awaitable[T]], name: str = "t-ask"
) -> str:
    """Register a command that returns ``await ask(ctx)``."""

    @command(name)
    async def fn(ctx: CommandContext) -> Any:
        return await ask(ctx)

    api.register_command(fn)
    return name


async def start_prompt[T](
    api: PluginApi, ask: Callable[[CommandContext], Awaitable[T]]
) -> asyncio.Task[Any]:
    """Run an asking command in a task and wait until its prompt is active."""
    name = asking(api, ask, name=f"t-ask-{id(ask) & 0xFFFF:x}")
    task = asyncio.create_task(api.commands.run(name))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    return task
