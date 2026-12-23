"""Commands as Python interfaces: what binds, callers and implementations name.

An ``AbstractCommand`` is a Command's public declaration, in its owner's
``interfaces/commands.py``: its name, signature and documentation, with no
behaviour. ``@implements`` gives it some. This module is a leaf, so
``ui/keymap.py`` can import it.
"""

from __future__ import annotations

import functools
import inspect
import re
import types
import typing
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol, overload

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.activity import Activity
    from kelpye.interfaces.text.buffer_type import BufferType


class _Asked:
    def __repr__(self) -> str:
        return "ASKED"


ASKED: Final[Any] = _Asked()
"""A declared default: a caller may leave the argument out, and the user is
asked for it. Every implementation must then have an ``Ask`` for it."""


@dataclass(frozen=True, slots=True)
class CommandMark:
    """What ``@command`` or ``@abstract_command`` recorded."""

    name: str
    doc: str
    label: str | None = None
    consequence: str | None = None
    applies_to: tuple[BufferType, ...] = ()
    jump: bool = False
    during: tuple[Activity, ...] = ()
    internal: bool = False

    def __post_init__(self) -> None:
        if self.internal != ("--" in self.name):
            raise ValueError(f"{self.name!r}: an internal command's name has '--' after its prefix "
                             "(e.g. bufferline--click), and only an internal command's does")


class CommandRef[**P, R]:
    """A Command as an object to bind, run or look up; the base of
    ``AbstractCommand`` and ``Command``. Equal when declared at the same
    place under the same name, so a Reload's copy equals the old one."""

    def __init__(self, mark: CommandMark, fn: Callable[P, Any]) -> None:
        self.mark = mark
        self.fn = fn
        self.__doc__ = mark.doc

    @property
    def name(self) -> str:
        return self.mark.name

    @property
    def origin(self) -> str:
        """``module:qualname`` of the function."""
        return f"{self.module}:{self.fn.__qualname__}"

    @property
    def module(self) -> str:
        """The module it is declared in, which says whose Command it is."""
        return self.fn.__module__

    @property
    def defined_at(self) -> str | None:
        """``file:line`` of the function."""
        return source_of(self.fn)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, CommandRef) and (self.name, self.origin) == (other.name, other.origin)

    def __hash__(self) -> int:
        return hash((self.name, self.origin))

    def __repr__(self) -> str:
        return f"<{self.name}>"

    @functools.cached_property
    def signature(self) -> inspect.Signature:
        """The arguments a caller may give, annotations resolved."""
        return inspect.signature(self.fn, eval_str=True)

    def with_args(self, *args: P.args, **kwargs: P.kwargs) -> CommandCall[R]:
        """This Command with arguments, for a binding or a run. Raises
        TypeError here, at the caller's line, for arguments it doesn't take."""
        try:
            bound = self.signature.bind(*args, **kwargs)
        except TypeError as e:
            raise TypeError(f"{self.name}: {e}") from None
        for name, value in bound.arguments.items():
            wanted = self.signature.parameters[name].annotation
            if not _fits(value, wanted):
                raise TypeError(f"{self.name}: {name} takes {inspect.formatannotation(wanted)}, not {value!r:.80}")
        return CommandCall(self, tuple(bound.arguments.items()))


class AbstractCommand[**P, R](CommandRef[P, R]):
    """A Command declared apart from what it does. Any Plugin may implement
    it (``implements``): the user's own implementation runs, else that of
    the Plugin enabled last."""


@dataclass(frozen=True, slots=True)
class CommandCall[R]:
    """A Command and explicit arguments (``CommandRef.with_args``)."""

    command: CommandRef[..., R]
    args: tuple[tuple[str, Any], ...] = field(default=())


class NoArgs[R](Protocol):
    """A Command that can run given no arguments: none of its parameters is
    required, or it is ``ASKED``. A static view of ``CommandRef``."""

    @property
    def name(self) -> str: ...

    def with_args(self) -> CommandCall[R]: ...


type Runnable[R] = NoArgs[R] | CommandCall[R]
"""What a binding or a run takes."""


def as_call[R](command: Runnable[R]) -> CommandCall[R]:
    """``command`` as a call. Raises TypeError for anything else, or for a
    bare Command with a required argument."""
    if isinstance(command, CommandCall):
        return command
    if isinstance(command, CommandRef):
        return command.with_args()
    raise TypeError(f"expected a Command, not {command!r:.80}")


class _Declare(Protocol):
    def __call__[**P, R](self, fn: Callable[P, R], /) -> AbstractCommand[P, R]: ...


def bare(command: NoArgs[Any]) -> CommandRef[..., Any]:
    """``command`` itself, for where no arguments can be given. Raises
    TypeError for anything else, or for one with a required argument."""
    if not isinstance(command, CommandRef):
        raise TypeError(f"expected a Command without arguments, not {command!r:.80}")
    command.with_args()
    return command


def abstract_command(name: str, *, label: str | None = None, consequence: str | None = None,
                     applies_to: BufferType | Sequence[BufferType] = (), jump: bool = False,
                     during: Activity | Sequence[Activity] = (), internal: bool = False) -> _Declare:
    """Declare a Command: the decorated function's signature is what callers
    pass and get back, its docstring the documentation, and its body is
    never run. Keywords are ``@command``'s. Declaring registers nothing."""
    mark = make_mark(name, label, consequence, applies_to, jump, during, internal)

    def declare[**P, R](fn: Callable[P, R], /) -> AbstractCommand[P, R]:
        return AbstractCommand(mark(name, inspect.getdoc(fn) or ""), fn)

    return declare


class _Implement[R](Protocol):
    @overload
    def __call__[**Q](self, fn: Callable[Q, Coroutine[Any, Any, R]], /) -> Callable[Q, Coroutine[Any, Any, R]]: ...
    @overload
    def __call__[**Q](self, fn: Callable[Q, R], /) -> Callable[Q, R]: ...


def implements[R](command: AbstractCommand[..., R]) -> _Implement[R]:
    """Mark a function as an implementation of ``command``, for
    ``PluginApi.register_command``. Returns the function itself (a wrapper
    of a bound method, which can't carry the mark). It takes
    the declared parameters by name, after any ``CommandContext``, ``View``
    and ``Buffer``, and says how they are filled (``Ask``, ``PendingArg``)."""
    if not isinstance(command, AbstractCommand):
        raise TypeError(f"only an @abstract_command can be implemented, not {command!r:.80}")

    def mark(fn: Any) -> Any:
        target = fn
        if inspect.ismethod(fn):

            @functools.wraps(fn)
            def target(*args: Any, **kwargs: Any) -> Any:
                return fn(*args, **kwargs)

        setattr(target, _IMPLEMENTS, command)
        return target

    return mark


_IMPLEMENTS = "__kelpye_implements__"


def implemented_by(fn: Callable[..., Any]) -> AbstractCommand[..., Any] | None:
    """The declaration ``@implements`` named on ``fn``, or None."""
    return getattr(fn, _IMPLEMENTS, None)


def make_mark(name: str | None, label: str | None, consequence: str | None,
              applies_to: BufferType | Sequence[BufferType], jump: bool, during: Activity | Sequence[Activity],
              internal: bool) -> Callable[[str, str], CommandMark]:
    """Check both decorators' keywords (see ``command``) and return what makes the mark of a name and doc."""
    from kelpye.interfaces.runtime.activity import Activity
    from kelpye.interfaces.runtime.agent_permissions import MAX_CONSEQUENCE
    from kelpye.interfaces.text.buffer_type import BufferType
    from kelpye.interfaces.ui.keymap import MAX_LABEL, check_text

    if name is not None:
        check_command_name(name)
    if label is not None:
        check_text(label, MAX_LABEL)
    if consequence is not None:
        check_text(consequence, MAX_CONSEQUENCE)
    kinds = (applies_to,) if isinstance(applies_to, BufferType) else tuple(applies_to)
    if not all(isinstance(t, BufferType) for t in kinds):
        raise TypeError("applies_to takes a BufferType or a sequence of them")
    activities = (during,) if isinstance(during, Activity) else tuple(during)
    if not all(isinstance(a, Activity) for a in activities):
        raise TypeError("during takes an Activity or a sequence of them")
    return lambda name, doc: CommandMark(name, doc, label, consequence, kinds, jump, activities, internal)


_COMMAND_NAME = re.compile(r"[a-z0-9][a-z0-9.-]*")


def check_command_name(name: str) -> str:
    """Return ``name`` if it is a valid Command name (``[a-z0-9][a-z0-9.-]*``).
    Raises TypeError for a non-str, ValueError for an invalid name."""
    if not isinstance(name, str):
        raise TypeError(f"command name must be a str, not {type(name).__name__}; use @command()")
    if not _COMMAND_NAME.fullmatch(name):
        raise ValueError(f"invalid command name: {name!r}")
    return name


def source_of(fn: Callable[..., Any]) -> str | None:
    """``file:line`` of ``fn``, or None when it has no source."""
    fn = inspect.unwrap(fn)
    try:
        return f"{inspect.getsourcefile(fn)}:{inspect.getsourcelines(fn)[1]}"
    except (TypeError, OSError):
        return None


def _fits(value: object, wanted: Any) -> bool:
    """Whether ``value`` is the scalar, Literal or None ``wanted`` names; True when it names anything else."""
    wanted = getattr(wanted, "__value__", wanted)  # a ``type`` alias
    origin = typing.get_origin(wanted)
    if origin is typing.Annotated:
        return _fits(value, typing.get_args(wanted)[0])
    if origin in (typing.Union, types.UnionType):
        return any(_fits(value, w) for w in typing.get_args(wanted))
    if origin is Literal:
        return any(value == w and type(value) is type(w) for w in typing.get_args(wanted))
    if wanted in (None, type(None)):
        return value is None
    if wanted in (int, bool):
        return type(value) is wanted
    if isinstance(wanted, type) and issubclass(wanted, str):
        return isinstance(value, str) and (wanted is str or value in list(typing.cast(Any, wanted)))
    return True
