"""Providers along Scope paths (runtime/provider.py).

Rank: closer Scope first, then the Settings stack rank of the owner. A name
is answered once along a path: the closest registration, the newest at one
Scope. Disabled and excluded labelled Providers are dropped before that, so
none can hide another Provider of the same name.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING, Any, cast

from kelpye.implementations.core.owners import Owner
from kelpye.implementations.core.scopes import ScopeTable, refuse_view_types
from kelpye.interfaces.config.scope import Provenance, Scope, ScopePath
from kelpye.interfaces.core_settings import (
    PROVIDERS_DISABLED,
    PROVIDERS_LABELLED_EDITS,
    PROVIDERS_ORDER,
    PROVIDERS_TIMEOUT,
)
from kelpye.interfaces.runtime.events import ProvidersChanged
from kelpye.interfaces.runtime.provider import (
    Answer,
    Asking,
    BufferRequest,
    Excluded,
    Handler,
    Miss,
    ProviderGone,
    ProviderId,
    ProviderInfo,
    ProviderRef,
    Request,
)
from kelpye.interfaces.runtime.trace import LABEL, Label

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.core")

type _Fn = Callable[[Any], Awaitable[Any]]


@dataclass(eq=False, slots=True)
class _Provider:
    ref: ProviderRef
    owner: Owner
    scope: Scope
    handlers: dict[type[Request[Any]], _Fn]


class Providers:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._at: ScopeTable[_Provider] = ScopeTable()
        self._live: dict[ProviderId, _Provider] = {}
        self._ids = count(1)

    # --- registering ---------------------------------------------------------

    def add(self, owner: Owner, scope: Scope, name: str, handlers: Sequence[Handler[Any]]) -> ProviderRef:
        if not isinstance(name, str) or not LABEL.fullmatch(name):
            raise ValueError(f"bad provider name {name!r:.60}: expected {LABEL.pattern}")
        if not handlers:
            raise ValueError(f"provider {name!r} has no handlers")
        if not self.core.scopes.is_open(scope):
            raise ValueError(f"{scope} isn't open")
        refuse_view_types(scope, "a Provider")
        fns: dict[type[Request[Any]], _Fn] = {}
        for handler in handlers:
            if not isinstance(handler, Handler):
                raise TypeError(f"expected a Handler (Request.answered_by), not {type(handler).__name__}")
            _check_request_type(handler.request)
            if handler.request in fns:
                raise ValueError(f"provider {name!r} answers {handler.request.__qualname__} twice")
            if not callable(handler.fn):
                raise TypeError(f"{handler.request.__qualname__}'s handler isn't callable")
            fns[handler.request] = handler.fn
        id = ProviderId(next(self._ids))
        ref = ProviderRef(id, name, Provenance(owner.name, scope), owner.label, frozenset(fns))
        entry = _Provider(ref, owner, scope, fns)
        path = self.core.scopes.path_of(scope)

        def release() -> None:
            if self._live.pop(id, None) is None:
                return
            self._at.remove(scope, entry)
            self.core.publish(ProvidersChanged(scope=path, provider=ref, added=False))

        self._live[id] = entry
        self._at.add(scope, entry)
        self.core.publish(ProvidersChanged(scope=path, provider=ref, added=True))
        self.core.scopes.own(owner, scope, release)
        return ref

    def request_types(self, name: str | None = None) -> list[type[Request[Any]]]:
        return list(dict.fromkeys(k for p in self._live.values() for k in p.handlers
                                  if name is None or k.name == name))

    # --- choosing --------------------------------------------------------------

    def describe(self, request: type[Request[Any]], path: ScopePath) -> list[ProviderInfo]:
        """Every Provider of exactly ``request`` along ``path``: the asked ones
        first, by rank, then the excluded ones, closest first."""
        settings = self.core.settings
        disabled = settings.resolve_path(PROVIDERS_DISABLED, path)
        labelled = settings.resolve(PROVIDERS_LABELLED_EDITS)
        order = settings.get_path(PROVIDERS_ORDER, path)

        excluded: list[ProviderInfo] = []
        winners: list[_Provider] = []
        named: dict[str, _Provider] = {}
        for _, entries in self._at.along(path):
            here = [p for p in entries if request in p.handlers]
            here.sort(key=lambda p: -p.ref.id)  # newest first: it shadows the rest of its name at this Scope
            asked: list[_Provider] = []
            for p in here:
                match = next((d for d in disabled.value
                              if d.name in (None, p.ref.name) and d.request in (None, request.name)), None)
                if match is not None:
                    by = (disabled.keys or {}).get(match, disabled.provenance)
                    excluded.append(ProviderInfo(p.ref, None, Excluded.DISABLED, by))
                elif not request.labelled_providers and p.owner.label is not None:
                    excluded.append(ProviderInfo(p.ref, None, Excluded.LABELLED, None))
                elif request.edits and p.owner.label is not None and not labelled.value:
                    excluded.append(ProviderInfo(p.ref, None, Excluded.LABELLED_EDITS, labelled.provenance))
                elif (closer := named.get(p.ref.name)) is not None:
                    excluded.append(ProviderInfo(p.ref, None, Excluded.SHADOWED, closer.ref.provenance))
                else:
                    named[p.ref.name] = p
                    asked.append(p)
            asked.sort(key=lambda p: settings.rank(p.owner))
            winners.extend(asked)
        first = {name: i for i, name in enumerate(order)}
        winners.sort(key=lambda p: first.get(p.ref.name, len(first)))
        return [ProviderInfo(p.ref, rank, None, None) for rank, p in enumerate(winners)] + excluded

    # --- asking ----------------------------------------------------------------

    def ask[R](self, request: Request[R], path: ScopePath, timeout: float | None) -> Asking[R]:
        kind = type(request)
        refs = [i.provider for i in self.describe(kind, path) if i.rank is not None]
        seconds = self._timeout(timeout, path)
        tasks = [self._start(self._live[ref.id], request, seconds) for ref in refs]
        return _Asking(refs, tasks)

    async def ask_one[R](self, provider: ProviderRef, request: Request[R], path: ScopePath,
                         timeout: float | None) -> R | None:
        entry = self._live.get(provider.id)
        if entry is None:
            raise ProviderGone(provider.name)
        kind = type(request)
        if kind not in entry.handlers:
            raise TypeError(f"provider {provider.name!r} doesn't answer {kind.__qualname__}")
        disabled = self.core.settings.get_path(PROVIDERS_DISABLED, path)
        if any(d.name in (None, provider.name) and d.request in (None, kind.name) for d in disabled):
            return None
        if not kind.labelled_providers and entry.owner.label is not None:
            return None
        if kind.edits and entry.owner.label is not None and not self.core.settings.get(PROVIDERS_LABELLED_EDITS):
            return None
        task = self._start(entry, request, self._timeout(timeout, path))
        try:
            await asyncio.wait((task,))
        finally:
            task.cancel()
        result = None if task.cancelled() else task.result()
        return None if isinstance(result, Miss) else result

    def _timeout(self, timeout: float | None, path: ScopePath) -> float:
        if timeout is None:
            return self.core.settings.get_path(PROVIDERS_TIMEOUT, path)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not timeout > 0:
            raise ValueError(f"timeout must be seconds above 0, not {timeout!r:.30}")
        return float(timeout)

    def _start[R](self, p: _Provider, request: Request[R], timeout: float) -> asyncio.Task[R | Miss]:
        """Run ``p``'s handler as its owner, the caller staying the actor (``Core.spawn``)."""
        return self.core.spawn(self._answer(p, request, timeout), owner=p.owner,
                               name=f"provider {p.ref.name} of {p.owner}")

    async def _answer[R](self, p: _Provider, request: Request[R], timeout: float) -> R | Miss:
        """The handler's answer, or why there is none."""
        with self.core.tracer.span("provider.answer", provider=Label(p.ref.name),
                                   request=Label(request.name)) as span:
            miss: Miss | None = None
            value: R | None = None
            try:
                async with asyncio.timeout(timeout):
                    value = await p.handlers[type(request)](request)
            except TimeoutError:
                miss = Miss.TIMEOUT
                log.warning("provider %r of %s gave no answer within %gs for %s",
                            p.ref.name, p.owner, timeout, request.name)
            except Exception:  # a Provider's failure is its own, logged against it
                log.warning("provider %r of %s failed answering %s", p.ref.name, p.owner, request.name,
                            exc_info=True)
                miss = Miss.ERROR
            else:
                if isinstance(request, BufferRequest) and not request.rebased \
                        and request.buffer.version != request.version:
                    miss = Miss.STALE
                    log.warning("provider %r of %s answered after its Buffer changed for %s",
                                p.ref.name, p.owner, request.name)
                elif value is None or isinstance(value, Miss):
                    miss = Miss.NONE
            span.set("answered", miss is None)
            if miss is not None:
                span.set("miss", Label(miss.value))
                return miss
            return cast(R, value)


class _Asking[R](Asking[R]):
    def __init__(self, providers: list[ProviderRef], tasks: list[asyncio.Task[R | Miss]]) -> None:
        self._providers = providers
        self._tasks = tasks
        self._rank = {task: rank for rank, task in enumerate(tasks)}
        self._pending = set(tasks)
        self._ready: deque[Answer[R]] = deque()
        self._closed = False

    @property
    def providers(self) -> Sequence[ProviderRef]:
        return self._providers

    @property
    def misses(self) -> Mapping[ProviderRef, Miss]:
        misses: dict[ProviderRef, Miss] = {}
        for rank, task in enumerate(self._tasks):
            if task.cancelled() or (self._closed and not task.done()):
                misses[self._providers[rank]] = Miss.CANCELLED
            elif task.done() and isinstance(result := task.result(), Miss):
                misses[self._providers[rank]] = result
        return misses

    def _answer(self, task: asyncio.Task[R | Miss]) -> Answer[R] | None:
        if task.cancelled():
            return None
        value = task.result()
        if isinstance(value, Miss):
            return None
        rank = self._rank[task]
        return Answer(value, self._providers[rank], rank)

    def __aiter__(self) -> _Asking[R]:
        return self

    async def __anext__(self) -> Answer[R]:
        while not self._ready:
            if self._closed or not self._pending:
                raise StopAsyncIteration
            done, self._pending = await asyncio.wait(self._pending, return_when=asyncio.FIRST_COMPLETED)
            for task in sorted(done, key=self._rank.__getitem__):
                if (answer := self._answer(task)) is not None:
                    self._ready.append(answer)
        return self._ready.popleft()

    async def first(self) -> Answer[R] | None:
        try:
            for task in self._tasks:
                if self._closed:
                    return None
                await asyncio.wait((task,))
                if (answer := self._answer(task)) is not None:
                    return answer
            return None
        finally:
            await self.aclose()

    async def collect(self) -> Sequence[Answer[R]]:
        try:
            if self._tasks:
                await asyncio.wait(self._tasks)
            return [a for t in self._tasks if (a := self._answer(t)) is not None]
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        self._closed = True
        self._ready.clear()
        for task in self._tasks:
            task.cancel()

    async def __aenter__(self) -> _Asking[R]:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()


def _check_request_type(cls: object) -> None:
    if not (isinstance(cls, type) and issubclass(cls, Request)):
        raise TypeError(f"expected a Request type, not {cls!r:.60}")
    params = vars(cls).get("__dataclass_params__")
    if params is None or not params.frozen or not dataclasses.is_dataclass(cls):
        raise TypeError(f"{cls.__qualname__} isn't a frozen dataclass")
    if not isinstance(getattr(cls, "name", None), str):
        raise TypeError(f"{cls.__qualname__} has no name")
