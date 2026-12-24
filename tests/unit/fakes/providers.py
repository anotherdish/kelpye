"""A scriptable Provider (runtime/provider.py) for tests of the Plugins that
ask Requests: lang, completion and agent-ask.

``FakeProvider(api, name, script)`` registers a Provider named ``name``
answering each Request type in ``script`` with its ``Reply``, as a child
owner of ``api`` (labelled when ``label`` is given), at ``at``'s Scope when
given. ``set`` changes a reply; ``asked`` and ``cancelled`` record the
Requests it got and the ones whose handler was cancelled.

A ``Reply`` is the answer itself, None (nothing to say), a function of the
Request returning either (sync or async), ``Raise`` (the handler raises),
``Slow`` (answers after a delay) or ``Gated`` (answers once ``open``ed, for
deterministic ordering).
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from kelpye.interfaces.config.scope import GLOBAL_PATH, ScopeRef
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.extension import ChildRegistrar, Registrar
from kelpye.interfaces.runtime.provider import Handler, ProviderRef, Request
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.requests import DiagnosticsChanged


@dataclass(frozen=True, slots=True)
class Raise:
    """The handler raises ``error``."""

    error: BaseException = field(default_factory=lambda: RuntimeError("fake provider failed"))


@dataclass(frozen=True, slots=True)
class Slow:
    """Answer ``reply`` after ``seconds``."""

    seconds: float
    reply: Any = None


@dataclass(eq=False)
class Gated:
    """Answer ``reply`` once ``open`` is called (at once if it already was)."""

    reply: Any = None
    _gate: asyncio.Event = field(default_factory=asyncio.Event, init=False, repr=False)

    def open(self) -> None:
        self._gate.set()

    @property
    def opened(self) -> bool:
        return self._gate.is_set()

    async def wait(self) -> None:
        await self._gate.wait()


type Reply[R] = R | None | Callable[[Request[R]], R | None | Awaitable[R | None]] | Raise | Slow | Gated

_seq = itertools.count(1)


async def _resolve(reply: Any, request: Request[Any]) -> Any:
    if isinstance(reply, Raise):
        raise reply.error
    if isinstance(reply, Slow):
        await asyncio.sleep(reply.seconds)
        return await _resolve(reply.reply, request)
    if isinstance(reply, Gated):
        await reply.wait()
        return await _resolve(reply.reply, request)
    if callable(reply) and not isinstance(reply, type):
        result = reply(request)
        return await result if inspect.isawaitable(result) else result
    return reply


class FakeProvider:
    """One Provider, registered on construction and withdrawn by ``close``."""

    def __init__(self, api: Registrar, name: str, script: Mapping[type[Request[Any]], Reply[Any]], *,
                 at: View | Buffer | Location | BufferType | ScopeRef | None = None,
                 label: str | None = None) -> None:
        if not script:
            raise ValueError("a FakeProvider answers at least one Request type")
        self._replies: dict[type[Request[Any]], Any] = dict(script)
        self.asked: list[Request[Any]] = []
        self.cancelled: list[Request[Any]] = []
        self.owner: ChildRegistrar = api.child(f"fake-provider-{next(_seq)}", label=label)
        registrar = self.owner.in_scope(at) if at is not None else self.owner
        self.ref: ProviderRef = registrar.add_provider(name, *(self._handler(t) for t in self._replies))

    def _handler(self, request: type[Request[Any]]) -> Handler[Any]:
        async def answer(req: Request[Any]) -> Any:
            self.asked.append(req)
            try:
                return await _resolve(self._replies[type(req)], req)
            except asyncio.CancelledError:
                self.cancelled.append(req)
                raise

        return request.answered_by(answer)

    def set(self, request: type[Request[Any]], reply: Reply[Any]) -> None:
        """Answer ``request`` with ``reply`` from now on; KeyError for a type
        not in the script (handlers are fixed when registered)."""
        if request not in self._replies:
            raise KeyError(f"{request.__name__} isn't in this provider's script")
        self._replies[request] = reply

    def asked_of[Q: Request[Any]](self, request: type[Q]) -> list[Q]:
        """The Requests of type ``request`` asked so far."""
        return [r for r in self.asked if type(r) is request]  # type: ignore[misc]

    def changed(self, locations: frozenset[Location] | None = None) -> None:
        """Emit ``DiagnosticsChanged`` as this Provider's owner."""
        self.owner.emit(DiagnosticsChanged(scope=GLOBAL_PATH, locations=locations))

    def close(self) -> None:
        """Withdraw the Provider (its owner goes away)."""
        self.owner.close()


__all__ = ["FakeProvider", "Gated", "Raise", "Reply", "Slow"]
