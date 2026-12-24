"""View Types: how a View is being used, as a Scope (CONTEXT.md).

A Buffer Type says what a Buffer is; a View Type says how a View works right
now, such as evil's ``NORMAL``. It is a Scope like any other: bind keys at
``NORMAL``, or at ``PYTHON & NORMAL`` for normal state in Python Buffers.

A type is a module-level value, declared in the owning Plugin's
``interfaces`` module and registered by that Plugin
(``PluginApi.register_view_type``). As with a Buffer Type, it is its name:
the core uses the registered type of that name, parent and label included.

A *family* is every type under one root. A View is in at most one type of
each family, and in every ancestor of it: a View in ``NORMAL`` is in
``EVIL`` and ``INPUT`` too. ``View.enter`` takes the place of the family's
current type; types of other families stay. Where two families bind the same
key, the one entered most recently wins; changing type within a family
doesn't count as entering it again.

``INPUT`` is the core's family for who gets the keys. An editing scheme puts
its types under it, so ``LIVE_INPUT``, where keys go to the content,
takes the scheme's place and none of its keys leak in.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Protocol, final

from kelpye.interfaces.config.scope import Provenance, Scope

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MAX_VIEW_TYPE_NAME = 32
"""Characters in a View Type's name."""
MAX_VIEW_TYPE_DEPTH = 8
"""Types in a lineage, the type itself included."""
MAX_VIEW_TYPE_LABEL = 32
"""Characters in a View Type's label."""


@final
@dataclass(frozen=True, slots=True)
class ViewType(Scope):
    """A View Type. ``label`` is shown in the mode line, and ``""`` shows
    nothing; ``doc`` by describe commands. Values with the same name are
    equal, whatever their label, parent or doc.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or is
    longer than ``MAX_VIEW_TYPE_NAME``, a label longer than
    ``MAX_VIEW_TYPE_LABEL`` or with control characters, or a lineage longer
    than ``MAX_VIEW_TYPE_DEPTH`` or naming one type twice.
    """

    kind: ClassVar[str] = "view_type"
    name: str
    label: str = field(default="", compare=False)
    parent: ViewType | None = field(default=None, compare=False)
    doc: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_VIEW_TYPE_NAME or not _NAME.fullmatch(self.name):
            raise ValueError(f"invalid View Type name: {self.name!r:.40}")
        if (not isinstance(self.label, str) or len(self.label) > MAX_VIEW_TYPE_LABEL
                or (self.label and not self.label.isprintable())):
            raise ValueError(f"invalid View Type label: {self.label!r:.40}")
        names = [t.name for t in self.lineage]
        if len(names) > MAX_VIEW_TYPE_DEPTH:
            raise ValueError(f"a View Type lineage has at most {MAX_VIEW_TYPE_DEPTH} types")
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name!r} names one type twice in its lineage")

    @property
    def key(self) -> str:
        return self.name

    @property
    def axis(self) -> tuple[str, ...]:
        return (self.kind, self.family.name)

    @property
    def lineage(self) -> tuple[ViewType, ...]:
        """This type, then its parent, and so on: the order its Scopes take
        in a path."""
        out: list[ViewType] = []
        t: ViewType | None = self
        while t is not None:
            out.append(t)
            t = t.parent
        return tuple(out)

    @property
    def family(self) -> ViewType:
        """The root of its lineage."""
        return self.lineage[-1]

    def is_a(self, other: ViewType) -> bool:
        """Whether this is ``other`` or descends from it."""
        return other in self.lineage

    def __str__(self) -> str:
        return f"{self.name} view"


INPUT = ViewType("input", doc="Who gets a View's keys: the family of editing schemes and of LIVE_INPUT.")
LIVE_INPUT = ViewType("live-input", "input", parent=INPUT,
                      doc="Keys go to the content, such as a terminal's program or a console's input line.")
CORE_VIEW_TYPES = (INPUT, LIVE_INPUT)
"""Registered by the core."""


class ViewTypes(Protocol):
    """The registered View Types."""

    def get(self, name: str) -> ViewType | None: ...

    def all(self) -> Sequence[ViewType]:
        """In registration order, the core's first."""
        ...

    def provenance(self, type: ViewType) -> Provenance | None:
        """Who registered ``type``; None if nobody has."""
        ...
