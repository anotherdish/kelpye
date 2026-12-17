"""Scopes: where configuration and behaviour attach, the Layers that order
writes within a Scope, and the provenance record that says where a value
came from (CONTEXT.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal

from kelpye.interfaces.hosts.location import HostId, Location

if TYPE_CHECKING:
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.text.buffer_type import BufferType
    from kelpye.interfaces.ui.view import View


class ScopeKind(IntEnum):
    """Scope levels. Lower values are more specific and win a lookup.

    Order: view > buffer > directory > buffer type > global. A directory's
    config beats a Buffer Type's defaults, and a type's keys beat global
    ones.
    """

    VIEW = 0
    BUFFER = 1
    DIRECTORY = 2
    BUFFER_TYPE = 3
    GLOBAL = 4


@dataclass(frozen=True, slots=True)
class ScopeRef:
    """One concrete Scope. What ``key`` holds for each kind:

    - VIEW: the ViewId.
    - BUFFER: the BufferId.
    - DIRECTORY: the directory's ``Location.uri()`` (build it with ``directory``).
    - BUFFER_TYPE: the Buffer Type's name (``BufferType.scope``).
    - GLOBAL: ``""``.

    ``key`` is ``""`` exactly for GLOBAL (ValueError otherwise).
    """

    kind: ScopeKind
    key: str = ""

    def __post_init__(self) -> None:
        if (self.key == "") != (self.kind is ScopeKind.GLOBAL):
            raise ValueError(f"invalid key {self.key!r} for a {self.kind.name} scope")


GLOBAL = ScopeRef(ScopeKind.GLOBAL)


def directory(host: HostId, path: str | PurePosixPath = "/") -> ScopeRef:
    """The DIRECTORY Scope of ``path`` on ``host``; ``directory(host)`` is the
    Host's root. Raises ValueError for a relative or unnormalized path.
    """
    return ScopeRef(ScopeKind.DIRECTORY, Location(host, PurePosixPath(path)).uri())


type ScopePath = tuple[ScopeRef, ...]
"""Scopes from most to least specific, always ending with ``GLOBAL``.

DIRECTORY repeats for the directory and every ancestor, innermost first,
ending at the Host root. BUFFER_TYPE repeats along ``BufferType.lineage``.
The core computes paths (``View.scope``, ``Buffer.scope``); readers pass an
``At`` and never build them.
"""

GLOBAL_PATH: ScopePath = (GLOBAL,)
"""The path of something global, e.g. a global Event's ``scope``."""


type At = View | Buffer | Location | BufferType | None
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
- ``"configured"``: values written from the user's choices: the ``system``
  owner (``system-init.py``, ``UserApi.system_init``) and Plugin presets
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
Plugin, so in ``plugin`` its children come first. The ``system`` owner
ranks as if enabled at the start of its ``api.system_init()`` call, since
its values are defaults: every Plugin it enables ranks above it, so a
preset enabled in ``system-init.py`` beats ``system``'s own ``configured``
values. A narrower Scope always beats a higher Layer, so a Plugin's value for one Buffer beats ``init.py``'s global one.
"""


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a value or binding came from. Every ``describe-*`` command and
    every provenance view shows one of these.

    ``source`` names the owner that supplied it: a Plugin, Extension,
    ``system``, ``user`` or a config file. ``scope`` is None for a declared
    default, with ``source`` the declaring owner. ``rule`` names the
    Activation Rule involved, if there was one.

    ``layer`` is the source's ``Layer`` for a Setting value (``"default"``
    for a declared default); None for things that aren't layered, such as a
    Command, Service or Buffer Type registration. ``file`` and ``line`` say
    where the user's config code set it, for the ``system`` owner and the
    ``user`` Plugin: the innermost frame of the call that is in the user's
    config code (``system-init.py``, ``init.py``, or a module in the config
    directory), so a value set by a helper module ``init.py`` calls names
    that module; ``file`` is its path relative to the config directory (or
    ``"system-init.py"``), ``line`` the first line of the call in it. Both
    None otherwise.
    """

    source: str
    scope: ScopeRef | None
    rule: str | None = None
    file: str | None = None
    layer: Layer | None = None
    line: int | None = None
