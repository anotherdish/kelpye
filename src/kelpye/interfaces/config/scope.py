"""Scopes: where configuration and behaviour attach, the Layers that order
writes within a Scope, and the provenance record that says where a value
came from (CONTEXT.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, ClassVar, Literal, final, overload

from kelpye.interfaces.hosts.location import HostId, Location

if TYPE_CHECKING:
    from kelpye.interfaces.text.buffer import Buffer, BufferId
    from kelpye.interfaces.ui.view import View, ViewId


_KINDS = (
    (__name__, "ViewScope"), (__name__, "BufferScope"), (__name__, "DirectoryScope"),
    ("kelpye.interfaces.text.buffer_type", "BufferType"), ("kelpye.interfaces.runtime.activity", "Activity"),
    ("kelpye.interfaces.ui.view_type", "ViewType"), (__name__, "GlobalScope"),
)
"""Every kind of Scope but ``AllOf``, in the order they take on a path, narrowest first."""


class Scope:
    """Where something applies: a frozen value of one of the classes in
    ``_KINDS``, or several of them at once (``AllOf``). A Buffer Type, an
    Activity and a View Type are themselves Scopes. Subclassing it anywhere
    else raises TypeError.

    ``PYTHON & NORMAL`` applies where both do, and ``NORMAL | VISUAL``
    contributes at each (``AnyOf``). ``GLOBAL & x`` is ``x``. ``&`` takes at
    most one Scope of each ``axis``: a Buffer has one type, and a View is in
    one View Type of a family, so ``PYTHON & GO`` and ``NORMAL & INSERT``
    raise ValueError, as does ``NORMAL & EVIL``, which ``NORMAL`` implies.

    On a path (``ScopePath``) the order is view > buffer > directory >
    buffer type > activity > view type > global: a directory's config beats a
    Buffer Type's defaults, a type's keys beat a running Activity's, and
    those beat a View Type's. Scopes that hold together compare by their
    narrowest member, then the next; where one runs out, the one with more
    members is narrower. So ``PYTHON & NORMAL`` beats ``PYTHON``, which
    beats ``NORMAL``.

    ``kind`` and ``key`` name it on the wire and in traces, ``str`` in
    displays; code tells Scopes apart by class and value.
    """

    __slots__ = ()
    kind: ClassVar[str]

    def __init_subclass__(cls) -> None:  # runs twice for a slots dataclass, which is built again
        if (cls.__module__, cls.__qualname__) not in (*_KINDS, (__name__, "AllOf")):
            raise TypeError(f"{cls.__qualname__} can't be a kind of Scope: the kinds are fixed")

    @property
    def key(self) -> str:
        """Which one of its kind; ``""`` for GLOBAL."""
        raise NotImplementedError

    @property
    def axis(self) -> tuple[str, ...]:
        """What it is one choice of: two different Scopes of one axis are never
        combined with ``&``."""
        return (self.kind,)

    @property
    def members(self) -> tuple[Scope, ...]:
        """The Scopes that must all hold: itself, but for ``AllOf``."""
        return (self,)

    @overload
    def __and__(self, other: Scope) -> Scope: ...
    @overload
    def __and__(self, other: Scope | AnyOf) -> Scope | AnyOf: ...
    def __and__(self, other: Scope | AnyOf) -> Scope | AnyOf:
        if isinstance(other, AnyOf):
            return AnyOf.of(*(self & s for s in other.scopes))
        if not isinstance(other, Scope):
            return NotImplemented
        by_axis: dict[tuple[str, ...], Scope] = {}
        for m in (*self.members, *other.members):
            if m != GLOBAL and by_axis.setdefault(m.axis, m) != m:
                raise ValueError(f"{by_axis[m.axis]} and {m} can't be combined with &: name one of them")
        if len(by_axis) < 2:
            return next(iter(by_axis.values()), GLOBAL)
        return AllOf(tuple(sorted(by_axis.values(), key=lambda m: (kind_order(m), m.axis))))

    def __or__(self, other: Scope | AnyOf) -> Scope | AnyOf:
        if not isinstance(other, (Scope, AnyOf)):
            return NotImplemented
        return AnyOf.of(self, *(other.scopes if isinstance(other, AnyOf) else (other,)))

    def __str__(self) -> str:
        return f"{self.kind} scope"


def kind_order(scope: Scope) -> int:
    """Where ``scope``'s kind comes on a path: 0 is narrowest. Not for ``AllOf``."""
    return _KINDS.index((type(scope).__module__, type(scope).__qualname__))


@final
@dataclass(frozen=True, slots=True)
class AllOf(Scope):
    """Two or more Scopes that must all hold, made with ``&``, in one fixed
    order: ``A & B == B & A``."""

    kind: ClassVar[str] = "all"
    all: tuple[Scope, ...]

    @property
    def members(self) -> tuple[Scope, ...]:
        return self.all

    @property
    def key(self) -> str:
        return " & ".join(f"{m.kind}:{m.key}" for m in self.all)

    def __str__(self) -> str:
        return " & ".join(str(m) for m in self.all)


@final
@dataclass(frozen=True, slots=True)
class AnyOf:
    """Two or more Scopes to contribute at, made with ``|``: what is
    registered here is registered at each, with that Scope's own place in
    the stack. Not a Scope: nothing is looked up for one, or comes from one.
    """

    scopes: tuple[Scope, ...]

    @staticmethod
    def of(*scopes: Scope) -> Scope | AnyOf:
        """The Scopes, each once; the Scope itself when that leaves one."""
        once = tuple(dict.fromkeys(scopes))
        return once[0] if len(once) == 1 else AnyOf(once)

    def __and__(self, other: Scope | AnyOf) -> Scope | AnyOf:
        if not isinstance(other, (Scope, AnyOf)):
            return NotImplemented
        return AnyOf.of(*(a & b for a in self.scopes for b in alternatives(other)))

    def __or__(self, other: Scope | AnyOf) -> Scope | AnyOf:
        if not isinstance(other, (Scope, AnyOf)):
            return NotImplemented
        return AnyOf.of(*self.scopes, *alternatives(other))

    def __str__(self) -> str:
        return " | ".join(str(s) for s in self.scopes)


def alternatives(scope: Scope | AnyOf) -> tuple[Scope, ...]:
    """The Scopes ``scope`` contributes at."""
    return scope.scopes if isinstance(scope, AnyOf) else (scope,)


@final
@dataclass(frozen=True, slots=True)
class ViewScope(Scope):
    kind: ClassVar[str] = "view"
    id: ViewId

    @property
    def key(self) -> str:
        return self.id


@final
@dataclass(frozen=True, slots=True)
class BufferScope(Scope):
    kind: ClassVar[str] = "buffer"
    id: BufferId

    @property
    def key(self) -> str:
        return self.id


@final
@dataclass(frozen=True, slots=True)
class DirectoryScope(Scope):
    """A directory on a Host, and everything under it (see ``directory``)."""

    kind: ClassVar[str] = "directory"
    location: Location

    @property
    def key(self) -> str:
        return self.location.uri()

    def __str__(self) -> str:
        return f"directory {self.key}"


@final
@dataclass(frozen=True, slots=True)
class GlobalScope(Scope):
    kind: ClassVar[str] = "global"

    @property
    def key(self) -> str:
        return ""


GLOBAL = GlobalScope()


def directory(host: HostId, path: str | PurePosixPath = "/") -> DirectoryScope:
    """The DIRECTORY Scope of ``path`` on ``host``; ``directory(host)`` is the
    Host's root. Raises ValueError for a relative or unnormalized path.
    """
    return DirectoryScope(Location(host, PurePosixPath(path)))


type ScopePath = tuple[Scope, ...]
"""Scopes from most to least specific, always ending with ``GLOBAL``.

DIRECTORY repeats for the directory and every ancestor, innermost first,
ending at the Host root. BUFFER_TYPE repeats along ``BufferType.lineage``.
ACTIVITY repeats for each running Activity, newest started first, and
VIEW TYPE along the ``ViewType.lineage`` of each type the View is in, the
most recently entered family first; both in a View's path only. Never an
``AllOf``: one holds where all its members are on the path. The core computes
paths (``View.scope_path``, ``Buffer.scope_path``); readers pass an ``At``
and never build them.
"""

GLOBAL_PATH: ScopePath = (GLOBAL,)
"""The path of something global, e.g. a global Event's ``scope``."""


type At = View | Buffer | Location | Scope | None
"""What a lookup (Settings, Keymaps, Services) is for. The core turns it
into a ScopePath:

- a View or Buffer: its ``scope_path``. A closed one reads the path it had
  when it closed, so values at its own Scope are gone.
- a Location: it names a directory. That directory and each ancestor,
  innermost first, then GLOBAL; for a file, pass its
  ``Location.parent``.
- a Scope: what everything there shares, e.g. a Buffer Type's ``lineage``,
  then GLOBAL, for a describe view of the type. For an ``AllOf``, its
  members' paths together, each member in place of what was on its axis: so
  ``view.scope & VISUAL`` is the View as if it were in ``VISUAL``.
- None: GLOBAL alone.

Settings cut the path to the Setting's ``read_at``, so a too-general
``at`` reads fewer levels and never raises.
"""


type Layer = Literal["default", "plugin", "configured", "workspace", "user"]
"""Whose choice a Setting value or Keymap is, lowest to highest. The core
derives it from the owner that wrote it; callers never name it.

- ``"default"``: declared Setting defaults and the core's own Keymaps.
- ``"plugin"``: what a Plugin or Extension writes (its ``activate``, its
  Extension instances), and the children of a Plugin or of the ``user``
  Plugin. Any other child is in its parent's Layer.
- ``"configured"``: values written from the user's choices: Plugin presets
  (``PluginApi.preset``), such as a theme.
- ``"workspace"``: Directory Config values, at DIRECTORY Scopes only, after
  Workspace Policy filtering.
- ``"user"``: the ``user`` Plugin itself: ``init.py`` and what the user's
  code writes later through the same api.

Every Setting and Keymap lookup reads one stack, ordered by Scope
specificity first (innermost first, see ``ScopePath``), then by Layer
(highest first) within a Scope, then by Plugin rank within a Layer: the
Plugin enabled last first, a Plugin's children before the Plugin itself,
its newest child first. The ``user`` Plugin ranks as if enabled after every
Plugin, so in ``plugin`` its children come first. A narrower Scope always beats a higher Layer, so a Plugin's value for one Buffer beats ``init.py``'s global one.
"""


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a value or binding came from. Every ``describe-*`` command and
    every provenance view shows one of these.

    ``source`` names the owner that supplied it: a Plugin, Extension,
    ``user`` or a config file. ``scope`` is None for a declared
    default, with ``source`` the declaring owner. ``rule`` names the
    Activation Rule involved, if there was one.

    ``layer`` is the source's ``Layer`` for a Setting value (``"default"``
    for a declared default); None for things that aren't layered, such as a
    Command, Service or Buffer Type registration. ``file`` and ``line`` say
    where the user's config code set it, for the ``user`` Plugin: the
    innermost frame of the call that is in the user's config code
    (``init.py``, the starter, or a module in the config directory), so a
    value set by a helper module ``init.py`` calls names that module;
    ``file`` is its path relative to the config directory (or
    ``"starter.py"``), ``line`` the first line of the call in it. Both
    None otherwise.
    """

    source: str
    scope: Scope | None
    rule: str | None = None
    file: str | None = None
    layer: Layer | None = None
    line: int | None = None
