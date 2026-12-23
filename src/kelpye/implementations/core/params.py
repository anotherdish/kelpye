"""The one place a Command function's parameters are classified: at
registration (``commands.py``), into ``CommandSpec.params``, which runs and
the schema agents see (``plugins.agent.command_schema``) both read.
"""

from __future__ import annotations

import inspect
import sys
import typing
from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, Any

from kelpye.interfaces.runtime.command import Ask, CommandContext, CommandParam, Injected, PendingArg, RootArg
from kelpye.interfaces.runtime.declaration import ASKED, AbstractCommand
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import View

_INJECTED: tuple[tuple[Any, Injected], ...] = ((CommandContext, "ctx"), (View, "view"), (Buffer, "buffer"))
_BY_NAME = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def command_params(fn: Callable[..., Any]) -> tuple[CommandParam, ...]:
    """``fn``'s parameters in order. Annotations resolve including names
    local to the functions defining ``fn``, so call it while they run.
    Raises ValueError if ``fn`` has no signature, or if an annotation that
    names ``Ask`` can't be resolved, since its marker would be lost.
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{getattr(fn, '__name__', fn)!r} has no signature") from e
    hints = _hints(fn)
    out = []
    for p in sig.parameters.values():
        if hints is None:
            raw = p.annotation
            if isinstance(raw, str) and "Ask" in raw:
                raise ValueError(f"can't resolve the annotation of {p.name!r}: {raw}")
            hint: Any = None if isinstance(raw, str) or raw is inspect.Parameter.empty else raw
        else:
            hint = hints.get(p.name)
        base, marks = hint, ()
        if typing.get_origin(hint) is Annotated:
            base, *rest = typing.get_args(hint)
            marks = tuple(rest)
        ask = next((m for m in marks if isinstance(m, Ask)), None)
        pending = next((m.name or p.name for m in marks if isinstance(m, PendingArg)), None)
        inject = next((name for cls, name in _INJECTED if base is cls), None)
        out.append(CommandParam(p.name, base, inject, ask, pending,
                                has_default=p.default is not inspect.Parameter.empty, keyword=p.kind in _BY_NAME,
                                root=any(isinstance(m, RootArg) for m in marks), default=p.default))
    return tuple(out)


def implementation_params(declaration: AbstractCommand[..., Any], fn: Callable[..., Any]) -> tuple[CommandParam, ...]:
    """The parameters of a run of ``fn`` as ``declaration``'s implementation:
    what a caller sees from the declaration, how each is filled from ``fn``.
    Raises ValueError naming every way ``fn`` doesn't fit the declaration."""
    declared = {p.name: p for p in command_params(declaration.fn)}
    out: list[CommandParam] = []
    wrong: list[str] = []
    for p in declared.values():
        if p.inject is not None or p.ask is not None or p.pending is not None:
            wrong.append(f"the declaration's {p.name!r} says how it is filled, which is the implementation's to say")
    for p in command_params(fn):
        if p.inject is not None:
            out.append(p)
            continue
        want = declared.pop(p.name, None)
        if want is None:
            wrong.append(f"{p.name!r} isn't declared")
            continue
        asked = want.default is ASKED
        if p.type != want.type:
            wrong.append(f"{p.name!r} is {p.type!r}, declared {want.type!r}")
        if not p.keyword:
            wrong.append(f"{p.name!r} can't be passed by name")
        if p.root:
            wrong.append(f"{p.name!r}: RootArg belongs on the declaration")
        if asked != (p.ask is not None):
            wrong.append(f"{p.name!r} is declared ASKED and has no Ask" if asked else f"{p.name!r} has an Ask but isn't declared ASKED")
        if p.has_default and (asked or not want.has_default or p.default != want.default):
            wrong.append(f"{p.name!r} defaults to {p.default!r}, which isn't what the declaration says")
        out.append(replace(want, ask=p.ask, pending=p.pending, has_default=want.has_default and not asked))
    wrong += [f"{name!r} is missing" for name in declared]
    if wrong:
        raise ValueError(f"{fn.__qualname__} doesn't implement {declaration.name} ({declaration.defined_at}): {'; '.join(wrong)}")
    return tuple(out)


def _hints(fn: Callable[..., Any]) -> dict[str, Any] | None:
    """``get_type_hints``, retried with the locals of the functions that
    define ``fn``, so an ``Ask(using=helper)`` naming a local function
    resolves. None if the annotations can't be resolved.
    """
    try:
        return typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - retried below
        pass
    try:
        return typing.get_type_hints(fn, localns=_enclosing_locals(fn), include_extras=True)
    except Exception:  # noqa: BLE001 - checked per parameter by the caller
        return None


def _enclosing_locals(fn: Callable[..., Any]) -> dict[str, Any]:
    """The locals of the functions lexically enclosing ``fn`` that are still
    running on the stack, innermost first: the scopes a string annotation
    (``from __future__ import annotations``) would be evaluated in.

    A frame encloses ``fn`` when its code object holds ``fn``'s code as a
    constant; the search then continues outwards from that frame's code.
    A name used only in an annotation isn't captured in ``fn``'s closure,
    so the defining frames are the only place it can be found. This
    resolves while the command is registered from where it is defined.
    """
    code = getattr(inspect.unwrap(fn), "__code__", None)
    out: dict[str, Any] = {}
    frame = sys._getframe(1)
    while frame is not None and code is not None:
        if code in frame.f_code.co_consts:
            for k, v in frame.f_locals.items():
                out.setdefault(k, v)
            code = frame.f_code
        frame = frame.f_back
    return out
