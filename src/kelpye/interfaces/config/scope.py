"""Scopes: where configuration and behaviour attach, the Layers that order
writes within a Scope, and the provenance record that says where a value
came from (CONTEXT.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, ClassVar, Literal, final

from kelpye.interfaces.hosts.location import HostId, Location

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.activity import Activity
    from kelpye.interfaces.text.buffer import Buffer, BufferId
    from kelpye.interfaces.text.buffer_type import BufferType
    from kelpye.interfaces.ui.view import View, ViewId


_SEALED = frozenset({
    (__name__, "ViewScope"), (__name__, "BufferScope"), (__name__, "DirectoryScope"), (__name__, "GlobalScope"),
    ("kelpye.interfaces.text.buffer_type", "BufferType"), ("kelpye.interfaces.runtime.activity", "Activity"),
})


class Scope:
    """One concrete Scope: a frozen value of one of the classes in
    ``_SEALED``, one for each kind of Scope. A Buffer Type or an Activity is
    itself a Scope. Subclassing it anywhere else raises TypeError.

    On a path (``ScopePath``) the order is view > buffer > directory >
    buffer type > activity > global: a directory's config beats a Buffer
    Type's defaults, a type's keys beat a running Activity's, and an
    Activity's beat global ones.

    ``kind`` and ``key`` name it on the wire and in traces, ``str`` in
    displays; code tells Scopes apart by class and value.
    """

    __slots__ = ()
    kind: ClassVar[str]

    def __init_subclass__(cls) -> None:  # runs twice for a slots dataclass, which is built again
        if (cls.__module__, cls.__qualname__) not in _SEALED:
            raise TypeError(f"{cls.__qualname__} can't be a kind of Scope: the kinds are fixed")

    @property
    def key(self) -> str:
        """Which one of its kind; ``""`` for GLOBAL."""
        raise NotImplementedError

    def __str__(self) -> str:
        return f"{self.kind} scope"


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
ACTIVITY repeats for each running Activity, newest started first, in a
View's path only (``runtime/activity.py``). The core computes paths (``View.scope``, ``Buffer.scope``); readers pass an
``At`` and never build them.
"""

GLOBAL_PATH: ScopePath = (GLOBAL,)
"""The path of something global, e.g. a global Event's ``scope``."""


type At = View | Buffer | Location | BufferType | Activity | None
"""What a lookup (Settings, Keymaps, Services) is for. The core turns it
into a ScopePath:

- a View or Buffer: its ``scope``. A closed one reads the path it had
  when it closed, so values at its own Scope are gone.
- a Location: it names a directory. That directory and each ancestor,
  innermost first, then GLOBAL; for a file, pass its
  ``Location.parent``.
- a BufferType: its ``lineage``'s Scopes, then GLOBAL: what every Buffer
  of the type shares, e.g. for a describe view of the type.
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
