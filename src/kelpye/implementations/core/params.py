"""The one place a Command function's parameters are classified: at
registration (``commands.py``), into ``CommandSpec.params``, which runs and
the schema agents see (``plugins.agent.command_schema``) both read.
"""

from __future__ import annotations

import inspect
import sys
import typing
from collections.abc import Callable
from typing import Annotated, Any

from kelpye.interfaces.runtime.command import Ask, CommandContext, CommandParam, Injected, PendingArg, RootArg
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
                                root=any(isinstance(m, RootArg) for m in marks)))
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
