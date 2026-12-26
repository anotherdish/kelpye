"""Buffer Types: what a Buffer is, as a Scope (CONTEXT.md).

A Buffer Type is itself a Scope (``config/scope.py``), in every path
of a Buffer of that type, and of every View showing it, between DIRECTORY
and GLOBAL.
Whatever a Registrar contributes at a Scope it can contribute at a type
(``Registrar.in_scope(T)``): Keymaps and state Keymaps, Setting values,
Subscriptions and View decorators. Behaviour that needs an instance per
Buffer is an Extension attached with ``ActivationRule.types``.

A type is a module-level value, declared in the owning Plugin's
``interfaces`` module and registered by that Plugin
(``PluginApi.register_buffer_type``), so find-references on it lists every
use. Code refers to types by value; names are only for config files, the
wire and displays.

A type is its name. Wherever the core takes a type it uses the registered
type of that name, its family, parent and label included, never the value
it was handed; ``Buffer.type`` returns it too. So a value built elsewhere
with the same name and another parent can't pass for, or get around, the
registered type.

Two families of types:

- *File types* descend from ``TEXT``: what a file's content is, such as
  ``python``. Anyone may give a Buffer one.
- *Owned types* descend from ``SPECIAL`` or ``PROMPT``: content a Plugin
  generates and whose keys it owns, such as the Python Console. Only the
  Plugin that registered the type, or a sub-owner of it, gives it, through
  ``Buffers.create``, so a file Buffer never picks up an owned type's keys
  and Extensions. Only that Plugin registers types descending from it.

A name keeps its family for the core's life, so a Buffer that kept a file
type can't later be reached through an owned type of the same name.

Every Buffer has exactly one type, chosen by the first of:

1. A type given explicitly: ``Buffers.create(type=T)``,
   ``Buffers.open(type=T)`` or ``Buffers.set_type``. It stays until set
   again.
2. For a file Buffer, the ``buffers.type_files`` Setting read at its
   ``directory`` (``read_at="directory"``), then file-name rules
   (``PluginApi.buffer_type_files``): the ``user`` Plugin's first, then
   each Plugin's, the Plugin enabled last first. Only registered file
   types are chosen. Chosen again whenever an input changes: the Buffer's
   Location, the rules (a Plugin enabled, disabled or reloaded),
   ``buffers.type_files``, or Workspace Trust, before the call that
   changed it returns.
3. ``TEXT``.

Registration gates only choosing a type. A Buffer given its type
explicitly keeps it when the type's Plugin goes away; a type chosen by
that Plugin's rule is chosen again. What the Plugin contributed at the
type goes away with it, as everything it owned does. A Reload chooses
once, with the new Configuration in place, so a type that survives it
doesn't change.

When the type's name changes, Activation Rules are checked again, every
View showing the Buffer takes ``ui.initial_view_types`` at its new path, and
then ``BufferTypeChanged`` is published.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Protocol, final

from kelpye.interfaces.config.scope import Provenance, Scope

if TYPE_CHECKING:
    from kelpye.interfaces.hosts.location import Location
    from kelpye.interfaces.text.buffer import Buffer

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MAX_TYPE_NAME = 32
"""Characters in a Buffer Type's name."""
MAX_TYPE_DEPTH = 8
"""Types in a lineage, the type itself included."""
MAX_TYPE_LABEL = 32
"""Characters in a Buffer Type's label."""


@final
@dataclass(frozen=True, slots=True)
class BufferType(Scope):
    """A Buffer Type. ``label`` is shown in the mode line; ``doc`` by
    ``buffer-type-describe``. ``parent``'s Scope follows this type's in
    every path, so what is bound or set for the parent applies here unless
    this type overrides it.

    A type is its name: values with the same name are equal and hash
    alike, whatever their label, parent or doc, so the value a Reload
    imports matches the one Buffers hold. Every type but the core's has a
    parent, so each lineage ends in ``TEXT``, ``SPECIAL`` or ``PROMPT``.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or
    is longer than ``MAX_TYPE_NAME``, a label that is empty, longer than
    ``MAX_TYPE_LABEL`` or has control characters, or a lineage longer than
    ``MAX_TYPE_DEPTH`` or naming one type twice.
    """

    kind: ClassVar[str] = "buffer_type"
    name: str
    label: str = field(compare=False)
    parent: BufferType | None = field(default=None, compare=False)
    doc: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_TYPE_NAME or not _NAME.fullmatch(self.name):
            raise ValueError(f"invalid Buffer Type name: {self.name!r:.40}")
        if (not isinstance(self.label, str) or not self.label or len(self.label) > MAX_TYPE_LABEL
                or not self.label.isprintable()):
            raise ValueError(f"invalid Buffer Type label: {self.label!r:.40}")
        names = [t.name for t in self.lineage]
        if len(names) > MAX_TYPE_DEPTH:
            raise ValueError(f"a Buffer Type lineage has at most {MAX_TYPE_DEPTH} types")
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name!r} names one type twice in its lineage")

    @property
    def key(self) -> str:
        return self.name

    def __str__(self) -> str:
        return f"{self.name} type"

    @property
    def lineage(self) -> tuple[BufferType, ...]:
        """This type, then its parent, and so on: the order its Scopes take
        in a path."""
        out: list[BufferType] = []
        t: BufferType | None = self
        while t is not None:
            out.append(t)
            t = t.parent
        return tuple(out)

    @property
    def owned(self) -> bool:
        """True for an owned type: one descending from ``SPECIAL`` or
        ``PROMPT`` (see the module docstring)."""
        return self.lineage[-1] in (SPECIAL, PROMPT)

    def is_a(self, other: BufferType) -> bool:
        """True if ``other`` is this type or one of its ancestors."""
        return other in self.lineage


TEXT = BufferType("text", "Text", doc="Plain text, and the base of every file type.")
SPECIAL = BufferType("special", "Special", doc="Content a Plugin generates and whose keys it owns, such as a "
                     "listing, a transcript or an image. The base of owned types.")
PROMPT = BufferType("prompt", "Prompt", doc="The one-line input of a Prompt.")
CONSOLE = BufferType("console", "Console", parent=SPECIAL, doc="Something you type into and browse: a terminal, "
                     "the Python Console.")
TERMINAL = BufferType("terminal", "Terminal", parent=CONSOLE, doc="A terminal emulator; its text is the screen and "
                      "scrollback as of the last copy mode.")
HARNESS = BufferType("harness", "Agent", parent=TERMINAL, doc="A terminal running a coding agent the user launched, "
                     "one Agent Session.")

CORE_TYPES: tuple[BufferType, ...] = (TEXT, SPECIAL, PROMPT, CONSOLE, TERMINAL, HARNESS)
"""Registered by the core before any Plugin activates; their names can't be
registered again. The core sets ``ui.initial_view_types`` to ``{INPUT: None}``
at ``SPECIAL`` and ``PROMPT``, below every owner's value there, so Views of
owned types start in no editing scheme, and a modal Plugin's Keymaps
(evil's) apply there only where a Plugin or config sets one at the
type (evil's ``INSERT`` at ``PROMPT``)."""


class BufferTypes(Protocol):
    """The registered Buffer Types (``PluginApi.buffer_types``)."""

    def get(self, name: str) -> BufferType | None:
        """The registered type named ``name``, for ``buffer-type-set`` and
        config files."""
        ...

    def all(self) -> Sequence[BufferType]:
        """Every registered type, in registration order."""
        ...

    def provenance(self, type: BufferType) -> Provenance | None:
        """Who registered ``type``, or None if it isn't registered."""
        ...

    def chosen(self, buffer: Buffer) -> Provenance | None:
        """Why ``buffer`` has its type: who set it explicitly, or the rule
        or ``buffers.type_files`` value that chose it. None for the
        ``TEXT`` fallback."""
        ...

    def for_location(self, location: Location) -> tuple[BufferType, Provenance | None]:
        """The type a file Buffer at ``location`` would take now (step 2 or
        3 in the module docstring), with the Workspace and its Trust as
        they are, and the rule or Setting value that chose it, None for the
        ``TEXT`` fallback."""
        ...
