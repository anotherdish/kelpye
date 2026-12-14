"""The Buffer Type registry and choosing a file Buffer's type
(``kelpye.interfaces.text.buffer_type``).

A registration is held by name: wherever the core takes a type it uses the
registered value, rebuilt with the registered parent, so a value made
elsewhere can't bring its own family or lineage. Each name's family is kept
for the core's life. File Buffers whose type wasn't given explicitly are
chosen again, synchronously, whenever an input changes; a Reload holds that
back and chooses once at its end (``held``).
"""

from __future__ import annotations

import fnmatch
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import USER, Provenance, ScopeKind, ScopePath, ScopeRef
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.text.buffer_type import CORE_TYPES, PROMPT, SPECIAL, TEXT, BufferType

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.core import Core
    from kelpye.interfaces.text.buffer import Buffer

_CORE_NAMES = frozenset(t.name for t in CORE_TYPES)


@dataclass(eq=False, slots=True)
class _Registered:
    type: BufferType
    owner: Owner | None  # None: the core

    @property
    def source(self) -> str:
        return self.owner.name if self.owner is not None else "core"


@dataclass(eq=False, slots=True)
class _FileRule:
    type: BufferType  # held by name: looked up when choosing
    globs: tuple[str, ...]
    owner: Owner
    seq: int


class BufferTypesImpl:
    """Implements ``BufferTypes``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._types: dict[str, _Registered] = {t.name: _Registered(t, None) for t in CORE_TYPES}
        self._owned: dict[str, bool] = {t.name: t.owned for t in CORE_TYPES}  # each name's family, for life
        self._rules: list[_FileRule] = []
        self._rule_seq = count()
        self._held = 0

    def install_core_values(self) -> None:
        """``keys.initial_state`` None at ``SPECIAL`` and ``PROMPT``, as the
        core: set first, so every owner's value there wins."""
        for t in (SPECIAL, PROMPT):
            self.core.settings.values_for(self.core.owner, t.scope).set(core_settings.INITIAL_KEY_STATE, None)

    # --- BufferTypes ----------------------------------------------------------------

    def get(self, name: str) -> BufferType | None:
        r = self._types.get(name)
        return r.type if r is not None else None

    def all(self) -> Sequence[BufferType]:
        return [r.type for r in self._types.values()]

    def provenance(self, type: BufferType) -> Provenance | None:
        r = self._types.get(type.name)
        return Provenance(r.source, r.type.scope) if r is not None else None

    def chosen(self, buffer: Buffer) -> Provenance | None:
        b = self.core.buffers.get(buffer.id)
        return b.type_provenance if b is buffer else None

    def for_location(self, location: Location) -> tuple[BufferType, Provenance | None]:
        path: list[ScopeRef] = []
        ws = self.core.workspaces.containing(location)
        if ws is not None:
            path.append(ScopeRef(ScopeKind.WORKSPACE, ws.root.uri()))
        path.append(ScopeRef(ScopeKind.HOST, location.host))
        return self._choose(location, (*path, USER, ScopeRef(ScopeKind.DEFAULT)))

    # --- for the core ---------------------------------------------------------------

    def lineage(self, name: str) -> tuple[ScopeRef, ...]:
        """The TYPE Scopes of the type ``name``, for ``ScopeTargets.path_of``."""
        t = self.get(name)
        return tuple(x.scope for x in t.lineage) if t is not None else (ScopeRef(ScopeKind.TYPE, name),)

    def given(self, type: BufferType, *, creator: Owner | None = None, creating: bool = False) -> BufferType:
        """The registered value of ``type``, given explicitly to a Buffer.
        An owned type is given only at creation, by its Plugin's code or for
        a core type. Raises ValueError if it isn't registered, PermissionError
        for an owned type given otherwise."""
        if not isinstance(type, BufferType):
            raise TypeError(f"expected a BufferType, not {type.__class__.__name__}")
        r = self._types.get(type.name)
        if r is None:
            raise ValueError(f"Buffer Type {type.name!r} isn't registered")
        if r.type.owned:
            mine = r.owner is None or (creator is not None and creator.plugin == r.owner.plugin)
            if not (creating and mine):
                raise PermissionError(f"{type.name!r} is owned by {r.source}: only it creates Buffers of that type")
        return r.type

    def register(self, type: BufferType, owner: Owner) -> None:
        """``PluginApi.register_buffer_type``."""
        if not isinstance(type, BufferType):
            raise TypeError(f"expected a BufferType, not {type.__class__.__name__}")
        name = type.name
        if name in _CORE_NAMES:
            raise ValueError(f"{name!r} is a core Buffer Type")
        if type.parent is None:
            raise ValueError(f"Buffer Type {name!r} needs a parent")
        parent = self._types.get(type.parent.name)
        if parent is None:
            raise ValueError(f"{name!r}'s parent {type.parent.name!r} isn't registered")
        current = self._types.get(name)
        if current is not None and (current.owner is None or current.owner.plugin != owner.plugin):
            raise ValueError(f"Buffer Type {name!r} is registered by {current.source}")
        value = BufferType(name, type.label, parent=parent.type, doc=type.doc)  # ValueError for a cycle
        if self._owned.get(name, value.owned) != value.owned:
            family = "an owned" if self._owned[name] else "a file"
            raise ValueError(f"{name!r} was {family} type, and a name keeps its family")
        if parent.type.owned and parent.owner is not None and parent.owner.plugin != owner.plugin:
            raise PermissionError(f"only {parent.source} registers types under its owned type {parent.type.name!r}")
        rebuilt = self._rebuilt_descendants(value) if current is not None else {}
        if current is not None:
            current.type = value
            for n, t in rebuilt.items():
                self._types[n].type = t
        else:
            entry = _Registered(value, owner)
            self._types[name] = entry
            self._owned[name] = value.owned

            def release() -> None:
                if self._types.get(name) is entry:
                    del self._types[name]
                    self.rechoose()

            self.core.scopes.own(owner, USER, release)
        self.rechoose()
        self.core.invalidate()

    def _rebuilt_descendants(self, replaced: BufferType) -> dict[str, BufferType]:
        """The registered types below ``replaced``, rebuilt on its new value;
        ValueError (nothing changed) if a lineage would break."""
        out: dict[str, BufferType] = {replaced.name: replaced}
        for n, r in self._types.items():  # registration order: parents first
            parent = r.type.parent
            if n != replaced.name and parent is not None and parent.name in out:
                out[n] = BufferType(n, r.type.label, parent=out[parent.name], doc=r.type.doc)
        del out[replaced.name]
        return out

    def add_files(self, type: BufferType, globs: tuple[str, ...], owner: Owner) -> None:
        """``PluginApi.buffer_type_files``."""
        if not isinstance(type, BufferType):
            raise TypeError(f"expected a BufferType, not {type.__class__.__name__}")
        if not globs or any(not isinstance(g, str) or not g or "/" in g for g in globs):
            raise ValueError(f"need file-name globs without '/': {globs!r}")
        if self._owned.get(type.name):
            raise ValueError(f"{type.name!r} is an owned type: no rule gives it")
        rule = _FileRule(type, tuple(globs), owner, next(self._rule_seq))
        self._rules.append(rule)

        def release() -> None:
            self._rules.remove(rule)
            self.rechoose()

        self.core.scopes.own(owner, USER, release)
        self.rechoose()

    # --- choosing ------------------------------------------------------------------

    def _file_type(self, name: str) -> BufferType | None:
        r = self._types.get(name)
        return r.type if r is not None and not r.type.owned else None

    def _choose(self, location: Location, path: ScopePath) -> tuple[BufferType, Provenance | None]:
        """Step 2 or 3 of choosing (``text/buffer_type.py``) at ``path``."""
        file = location.path.name
        r = self.core.settings.resolve(core_settings.TYPE_FILES, path)
        for table in (r, *r.shadowed):
            for glob, name in table.value.items():
                if fnmatch.fnmatchcase(file, glob) and (t := self._file_type(name)) is not None:
                    return t, table.provenance
        plugins = self.core.plugins
        for rule in sorted(self._rules, key=lambda x: (plugins.rank(x.owner.plugin), -x.seq)):
            glob = next((g for g in rule.globs if fnmatch.fnmatchcase(file, g)), None)
            if glob is not None and (t := self._file_type(rule.type.name)) is not None:
                return t, Provenance(rule.owner.name, USER, rule=glob)
        return TEXT, None

    def choose(self, buffer: BufferImpl) -> tuple[BufferType, Provenance | None]:
        """The type rules give ``buffer`` now; TEXT without a Location."""
        if buffer.location is None:
            return TEXT, None
        path = tuple(ref for ref in buffer.scope if ref.kind is not ScopeKind.TYPE)
        return self._choose(buffer.location, path)

    def rechoose(self) -> None:
        """Choose again for every Buffer whose type rules chose (an input changed)."""
        if self._held or self.core.closed:
            return
        for b in list(self.core.buffers.open_buffers()):
            if not b.type_explicit and b.location is not None:
                self.core.buffers.retype(b, *self.choose(b))

    @contextmanager
    def held(self) -> Generator[None]:
        """Choose once, at the end, rather than at each change inside (a Reload)."""
        self._held += 1
        try:
            yield
        finally:
            self._held -= 1
            self.rechoose()

