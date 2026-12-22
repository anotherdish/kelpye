"""Providers: owners that answer Requests, many at once.

A Service has one implementation, the closest one (``Registrar.service``).
A Request is asked of every Provider that answers its type along a Scope
path (``Registrar.ask``); the asker decides what to do with the Answers,
e.g. take the best-ranked one or show them all.

A Provider is named (``Registrar.add_provider``) and owned like anything
else a Registrar contributes: it is withdrawn when its owner goes away.
Handlers return None when they have nothing to say, never an empty value.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, NewType, Protocol

from kelpye.interfaces.config.scope import Provenance
from kelpye.interfaces.runtime.trace import LABEL
from kelpye.interfaces.text.buffer import Buffer

REQUEST_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
"""A Request type's ``name``. Provider names follow ``trace.LABEL``."""


@dataclass(frozen=True, kw_only=True)
class Request[R]:
    """A question whose answers are ``R``. Subclasses are frozen dataclasses
    that set ``name`` (``REQUEST_NAME``; checked when the class is made).

    ``name`` is what Settings and describe views call the type; it needn't
    be unique, since a reloaded module makes a new class with the old name.
    ``edits``: answers change text or files. ``acts``: asking it changes
    things (runs something), so it is never asked on an agent's behalf.
    ``asked_by_agents``: Agent Sessions may list and ask it (``agent-ask``).
    ``labelled_providers``: labelled owners' Providers (an Agent Session's)
    are asked it; when False they are excluded (``Excluded.LABELLED``).
    """

    name: ClassVar[str]
    edits: ClassVar[bool] = False
    acts: ClassVar[bool] = False
    asked_by_agents: ClassVar[bool] = True
    labelled_providers: ClassVar[bool] = True

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        name = cls.__dict__.get("name")
        if name is not None and not (isinstance(name, str) and REQUEST_NAME.fullmatch(name)):
            raise ValueError(f"bad Request name {name!r:.60}: expected {REQUEST_NAME.pattern}")

    @classmethod
    def answered_by[Q: Request[Any]](cls: type[Q], fn: Callable[[Q], Awaitable[R | None]]) -> Handler[R]:
        """A Handler answering this exact Request type with ``fn``."""
        return Handler(cls, fn)


@dataclass(frozen=True, kw_only=True)
class BufferRequest[R](Request[R]):
    """A Request about ``buffer`` as it is at ``version``, taken when made.
    An answer finished after the Buffer changed is dropped, unless
    ``rebased``: the asker maps its positions through the later edits.
    """

    rebased: ClassVar[bool] = False

    buffer: Buffer
    version: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "version", self.buffer.version)


@dataclass(frozen=True, slots=True)
class Handler[R]:
    """One Request type and the function answering it (``Request.answered_by``)."""

    request: type[Request[R]]
    fn: Callable[[Any], Awaitable[R | None]]


ProviderId = NewType("ProviderId", int)
"""Never reused within a process."""


@dataclass(frozen=True, slots=True)
class ProviderRef:
    """A Provider as registered. Equal only to itself (by ``id``).

    ``provenance`` names its owner and Scope; ``label`` is the owner's
    Owner Label, if any.
    """

    id: ProviderId
    name: str = field(compare=False)
    provenance: Provenance = field(compare=False)
    label: str | None = field(compare=False)
    requests: frozenset[type[Request[Any]]] = field(compare=False)


@dataclass(frozen=True, slots=True)
class Answer[R]:
    """``provider``'s answer; ``rank`` is its index in ``Asking.providers``."""

    value: R
    provider: ProviderRef
    rank: int


class Miss(StrEnum):
    """Why a Provider gave no Answer."""

    NONE = "none"  # it had nothing to say
    TIMEOUT = "timeout"
    ERROR = "error"  # its handler raised
    STALE = "stale"  # the BufferRequest's Buffer changed first
    CANCELLED = "cancelled"  # the Asking closed first


class Asking[R](AsyncIterator[Answer[R]], AbstractAsyncContextManager["Asking[R]"], Protocol):
    """One ``Registrar.ask`` in flight. Iterating yields Answers in arrival
    order; a None answer is never yielded. Leaving ``async with`` closes it.
    """

    @property
    def providers(self) -> Sequence[ProviderRef]:
        """Who was asked, best rank first."""
        ...

    @property
    def misses(self) -> Mapping[ProviderRef, Miss]:
        """The Providers that finished without an Answer so far, and why.
        Once closed, every Provider still running counts as CANCELLED.
        """
        ...

    async def first(self) -> Answer[R] | None:
        """The best-ranked Answer: waits for every better-ranked Provider to
        finish, then cancels the rest and closes.
        """
        ...

    async def collect(self) -> Sequence[Answer[R]]:
        """Every Answer, sorted by rank, once all have finished; closes."""
        ...

    async def aclose(self) -> None:
        """Cancel the handlers still running. Calling it twice does nothing."""
        ...


class Excluded(StrEnum):
    """Why a Provider along the path isn't asked."""

    DISABLED = "disabled"  # providers.disabled
    SHADOWED = "shadowed"  # a closer Provider has its name
    LABELLED = "labelled"  # labelled owner, Request.labelled_providers False
    LABELLED_EDITS = "labelled-edits"  # labelled owner, edits=True Request, providers.labelled_edits off


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    """A Provider of a Request type, for describe views. ``rank`` is its
    place when asked, None when ``excluded``; ``by`` is the Provenance of
    the Setting value or Provider that excluded it.
    """

    provider: ProviderRef
    rank: int | None
    excluded: Excluded | None
    by: Provenance | None


@dataclass(frozen=True, slots=True)
class DisabledProvider:
    """A ``providers.disabled`` entry: Providers named ``name`` for Requests
    named ``request``. None matches any; at least one is set.
    """

    name: str | None = None
    request: str | None = None

    def __post_init__(self) -> None:
        if self.name is None and self.request is None:
            raise ValueError("a disabled provider needs a name, a request or both")
        if self.name is not None and not (isinstance(self.name, str) and LABEL.fullmatch(self.name)):
            raise ValueError(f"bad provider name {self.name!r:.60}: expected {LABEL.pattern}")
        if self.request is not None and not (isinstance(self.request, str) and REQUEST_NAME.fullmatch(self.request)):
            raise ValueError(f"bad request name {self.request!r:.60}: expected {REQUEST_NAME.pattern}")


class ProviderGone(LookupError):
    """The Provider was withdrawn."""
