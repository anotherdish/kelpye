"""Scopes: where configuration and behaviour attach, plus the provenance record
that says which Scope supplied a value (CONTEXT.md).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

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


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a value or binding came from. Every ``describe-*`` command and
    every provenance view shows one of these.

    ``source`` names the Plugin, Extension or config file that supplied it.
    ``scope`` is None for a declared default ("default"), with ``source``
    the declaring owner. ``rule`` names the Activation Rule involved, if
    there was one. ``file`` is the user config file whose code set it,
    ``"system-init.py"`` or ``"init.py"``, when ``source`` is the ``user``
    Plugin.
    """

    source: str
    scope: ScopeRef | None
    rule: str | None = None
    file: str | None = None
