"""Scopes: where configuration and behaviour attach, plus the provenance record
that says which Scope supplied a value (CONTEXT.md, ADR 0006).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class ScopeKind(IntEnum):
    """Scope levels. Lower values are more specific and win a lookup.

    Order: view > buffer > workspace > host > user > default.
    """

    VIEW = 0
    BUFFER = 1
    WORKSPACE = 2
    HOST = 3
    USER = 4
    DEFAULT = 5


@dataclass(frozen=True, slots=True)
class ScopeRef:
    """One concrete Scope. What ``key`` holds for each kind:

    - VIEW: the ViewId.
    - BUFFER: the BufferId.
    - WORKSPACE: the Workspace root's ``Location.uri()``.
    - HOST: the HostId.
    - USER and DEFAULT: ``""``.

    ``key`` is ``""`` exactly for USER and DEFAULT (ValueError otherwise).
    """

    kind: ScopeKind
    key: str = ""

    def __post_init__(self) -> None:
        if (self.key == "") != (self.kind in (ScopeKind.USER, ScopeKind.DEFAULT)):
            raise ValueError(f"invalid key {self.key!r} for a {self.kind.name} scope")


USER = ScopeRef(ScopeKind.USER)
DEFAULT = ScopeRef(ScopeKind.DEFAULT)

type ScopePath = tuple[ScopeRef, ...]
"""Scopes from most to least specific. It always ends with ``(USER, DEFAULT)``.

Kinds strictly increase along the path. Levels may be skipped (a Buffer
outside any Workspace has no WORKSPACE entry) but never repeated. The core
computes paths (``View.scope``, ``Buffer.scope``). Plugins never build them.
"""


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a value or binding came from. Every ``describe-*`` command and
    every provenance view shows one of these.

    ``source`` names the Plugin, Extension or config file that supplied it.
    ``rule`` names the Activation Rule involved, if there was one. ``file``
    is the user config file whose code set it, ``"system-init.py"`` or
    ``"init.py"``, when ``source`` is the ``user`` Plugin.
    """

    source: str
    scope: ScopeRef
    rule: str | None = None
    file: str | None = None
