"""Static contract for runtime/provider.py, checked by ``pyrefly check tests/typing``.

Rejected (checked by hand, can't live in a passing file): a handler for
``Hover`` returning ``int``; ``Hover.answered_by`` with a function taking
``Rename``; ``ask_one`` assigned to ``Answer``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, assert_type

from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.provider import Answer, Asking, BufferRequest, Handler, ProviderRef, Request


@dataclass(frozen=True, slots=True)
class HoverDoc:
    text: str


@dataclass(frozen=True, kw_only=True)
class Hover(BufferRequest[HoverDoc]):
    name: ClassVar[str] = "hover"
    line: int


@dataclass(frozen=True, kw_only=True)
class Rename(Request[tuple[str, ...]]):
    name: ClassVar[str] = "rename"
    edits: ClassVar[bool] = True
    to: str


async def hover(request: Hover) -> HoverDoc | None:
    assert_type(request.version, int)
    return HoverDoc(str(request.line))


async def rename(request: Rename) -> tuple[str, ...] | None:
    return None


async def check(api: Registrar, hover_request: Hover, provider: ProviderRef) -> None:
    assert_type(Hover.answered_by(hover), Handler[HoverDoc])
    assert_type(Rename.answered_by(rename), Handler[tuple[str, ...]])
    ref = api.add_provider("t-lsp", Hover.answered_by(hover), Rename.answered_by(rename))
    assert_type(ref, ProviderRef)

    asking = api.ask(hover_request)
    assert_type(asking, Asking[HoverDoc])
    assert_type(await asking.first(), Answer[HoverDoc] | None)
    async with api.ask(Rename(to="x")) as renames:
        async for answer in renames:
            assert_type(answer, Answer[tuple[str, ...]])
            assert_type(answer.value, tuple[str, ...])
    assert_type(await api.ask_one(provider, hover_request), HoverDoc | None)
    _: Any = api.describe_providers(Hover)
