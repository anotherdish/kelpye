"""Open Scope targets, Scope paths, what is registered along them, and the
one cleanup primitive.

``own(owner, scope, release)`` ties ``release`` to the owner and, for a Scope
with a target (VIEW, BUFFER), to that target; an ``AllOf`` closes with its
first member to close, an ``AnyOf`` with its last alternative. Every other
Scope is always open: what is registered at a Buffer or View
Type that isn't registered yet, or an Activity with no live run, waits there,
and no path holds it until it is; what is registered at a directory applies
to whatever comes to be under it.
Whichever goes away first runs ``release`` once and unlinks it from the
other. Every registration in the core goes through it.
"""

from __future__ import annotations

import logging
from bisect import insort
from collections.abc import Callable, Iterator, Sequence
from functools import lru_cache, partial
from itertools import count, groupby
from math import inf
from typing import TYPE_CHECKING, cast

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import (
    GLOBAL,
    GLOBAL_PATH,
    AllOf,
    AnyOf,
    At,
    BufferScope,
    DirectoryScope,
    Scope,
    ScopePath,
    ViewScope,
    alternatives,
    directory,
    kind_order,
)
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.ui.view import View

log = logging.getLogger("kelpye.core")

_HAS_TARGET = (ViewScope, BufferScope)
"""The Scopes that close, with their View or Buffer."""


@lru_cache(maxsize=4096)
def directories(dir: Location) -> ScopePath:
    """The DIRECTORY Scopes of ``dir`` and every ancestor, innermost first,
    ending at its Host's root."""
    return tuple(directory(dir.host, p) for p in (dir.path, *dir.path.parents))


def holds(scope: Scope, path: ScopePath) -> bool:
    """Whether ``scope`` applies on ``path``: all its members are on it."""
    if isinstance(scope, AllOf):
        return all(m in path for m in scope.all)
    return scope in path


def _joined(paths: Sequence[ScopePath]) -> ScopePath:
    """One path for several Scopes that hold together: the first, with what
    each later one says of an axis (the Buffer Type, one family of View
    Types...) in place of what it had there."""
    out = list(paths[0][:-1])
    for path in paths[1:]:
        for axis, group in groupby(path[:-1], key=lambda s: s.axis):
            new = list(group)
            at = next((i for i, s in enumerate(out) if s.axis == axis), None)
            if at is None:
                order = kind_order(new[0])
                at = next((i for i, s in enumerate(out) if kind_order(s) >= order), len(out))
            rest = [s for s in out[at:] if s.axis != axis]
            out[at:] = [*new, *rest]
    return (*out, GLOBAL)


def refuse_view_types(scope: Scope, what: str) -> None:
    """ValueError if ``scope`` depends on a View Type, for what can't change with one."""
    for m in scope.members:
        if isinstance(m, ViewType):
            raise ValueError(f"{what} can't depend on a View Type ({m.name}): Views change type as keys are pressed")


class ScopeTable[T]:
    """What is registered at each Scope, read along a path: every lookup by
    Scope goes through one. ``rank`` orders the items at one Scope; without
    it they stay in the order added.

    An ``AllOf`` is found through its first member, so a lookup costs what
    is registered on the path, not the combinations it could hold.
    """

    __slots__ = ("_items", "_joint", "_rank")

    def __init__(self, rank: Callable[[T], tuple[int, ...]] | None = None) -> None:
        self._items: dict[Scope, list[T]] = {}
        self._joint: dict[Scope, dict[AllOf, None]] = {}  # by first member
        self._rank = rank

    def add(self, scope: Scope, item: T) -> None:
        items = self._items.get(scope)
        if items is None:
            items = self._items[scope] = []
            if isinstance(scope, AllOf):
                self._joint.setdefault(scope.all[0], {})[scope] = None
        if self._rank is None:
            items.append(item)
        else:
            insort(items, item, key=self._rank)

    def remove(self, scope: Scope, item: T) -> None:
        """Take out ``item``, by identity; nothing if it isn't there."""
        items = self._items.get(scope, [])
        for i, x in enumerate(items):
            if x is item:
                del items[i]
                break
        if not items and self._items.pop(scope, None) is not None and isinstance(scope, AllOf):
            joint = self._joint[scope.all[0]]
            del joint[scope]
            if not joint:
                del self._joint[scope.all[0]]

    def at(self, scope: Scope) -> Sequence[T]:
        """The items at exactly ``scope``."""
        return self._items.get(scope, ())

    def scopes(self) -> Iterator[Scope]:
        """Every Scope with items."""
        return iter(self._items)

    def along(self, path: ScopePath) -> list[tuple[Scope, Sequence[T]]]:
        """Each Scope that holds on ``path`` and has items, narrowest first (``Scope``)."""
        found = [((float(i),), s) for i, s in enumerate(path) if s in self._items]
        if self._joint:
            index = {s: i for i, s in enumerate(path)}
            joint = [(tuple(sorted(float(index[m]) for m in both.all)), both)
                     for s in path for both in self._joint.get(s, ()) if all(m in index for m in both.all)]
            if joint:  # where one runs out of members, the longer is narrower
                every: list[tuple[tuple[float, ...], Scope]] = [*found, *joint]
                every.sort(key=lambda x: (*x[0], inf))
                return [(s, self._items[s]) for _, s in every]
        return [(s, self._items[s]) for _, s in found]


class ScopeTargets:
    def __init__(self, type_lineage: Callable[[BufferType], tuple[BufferType, ...]],
                 view_type_lineage: Callable[[ViewType], tuple[ViewType, ...]]) -> None:
        self._type_lineage = type_lineage  # the registered lineage of a Buffer Type
        self._view_type_lineage = view_type_lineage
        self._paths: dict[Scope, Callable[[], ScopePath]] = {}
        self._releases: dict[Scope, dict[int, Callable[[], None]]] = {}
        self._seq = count()

    def open(self, ref: Scope, path: Callable[[], ScopePath]) -> None:
        """Register a target. ``path`` gives its current Scope path."""
        self._paths[ref] = path
        self._releases.setdefault(ref, {})

    def close(self, ref: Scope) -> None:
        """Run every release tied to ``ref``, newest first. Idempotent."""
        self._paths.pop(ref, None)
        releases = self._releases.pop(ref, {})
        while releases:
            _, release = releases.popitem()
            try:
                release()
            except Exception:  # noqa: BLE001 - one failed release must not stop cleanup
                log.exception("cleanup for scope %s failed", ref)

    def is_open(self, scope: Scope) -> bool:
        return all(not isinstance(m, _HAS_TARGET) or m in self._paths for m in scope.members)

    def path_of(self, at: At) -> ScopePath:
        """``at`` as a Scope path (``config/scope.py``)."""
        if at is None:
            return GLOBAL_PATH
        if isinstance(at, Location):
            return (*directories(at), GLOBAL)
        if not isinstance(at, Scope):
            path = getattr(at, "scope_path", None)
            if not isinstance(path, tuple):
                raise TypeError(f"at takes a View, Buffer, Location, Scope or None, not {type(at).__name__}")
            return path
        if isinstance(at, AllOf):
            return _joined([self.path_of(m) for m in at.all])
        if at == GLOBAL:
            return GLOBAL_PATH
        if isinstance(at, BufferType):
            return (*self._type_lineage(at), GLOBAL)
        if isinstance(at, ViewType):
            return (*self._view_type_lineage(at), GLOBAL)
        if isinstance(at, DirectoryScope):
            return (*directories(at.location), GLOBAL)
        target = self._paths.get(at)
        # A closed target keeps a minimal path, so late lookups can't fail. An Activity always has it.
        return target() if target is not None else (at, GLOBAL)

    def provider_path(self, at: At) -> ScopePath:
        """``at``'s path for finding Providers: a View's or Buffer's own
        directories, then those of its ``workspace_binding.via`` not already
        on it, then the rest of its path. So tooling registered at the root of
        the Workspace serving a Buffer (a language server's) answers a file
        adopted from it. Any other ``at``, or a Buffer whose ``via`` is its own
        directory, gives ``path_of(at)``."""
        path = self.path_of(at)
        if at is None or isinstance(at, (Location, Scope)):
            return path
        buffer = cast("View", at).buffer if isinstance(path[0], ViewScope) else cast("Buffer", at)
        binding = buffer.workspace_binding
        if binding is None:
            return path
        on = set(path)
        via = tuple(d for d in directories(binding.via) if d not in on)
        if not via:
            return path
        end = max(i for i, ref in enumerate(path) if isinstance(ref, DirectoryScope)) + 1
        return (*path[:end], *via, *path[end:])

    def open_alternatives(self, scope: Scope | AnyOf) -> tuple[Scope, ...]:
        """The alternatives of ``scope`` still open: ``PYTHON | view`` is ``PYTHON`` once the
        View closes. All of them if none is, for the caller to refuse."""
        scopes = alternatives(scope)
        return tuple(s for s in scopes if self.is_open(s)) or scopes

    def own(self, owner: Owner | None, scope: Scope | AnyOf, release: Callable[[], object]) -> Callable[[], None]:
        """Tie ``release`` to ``owner`` and to ``scope``'s targets. Returns
        ``untrack``, for something that went away by itself. Raises
        ValueError if no alternative of ``scope`` is open.
        """
        scopes = self.open_alternatives(scope)
        for s in scopes:
            if not self.is_open(s):
                raise ValueError(f"{s} isn't open")
        untracks: list[Callable[[], None]] = []
        open_ = set(scopes)
        done = False

        def untrack() -> None:
            nonlocal done
            done = True
            for u in untracks:
                u()

        def fire() -> None:
            if done:
                return
            untrack()
            release()

        def closing(s: Scope) -> Callable[[], None]:
            def closed() -> None:
                open_.discard(s)
                if not open_:
                    fire()

            return closed

        for s in scopes:
            for m in s.members:
                if (table := self._releases.get(m)) is not None:
                    key = next(self._seq)
                    table[key] = closing(s)
                    untracks.append(partial(_forget, table, key))
        if owner is not None:
            untracks.append(owner.track(fire))
        return untrack


def _forget(table: dict[int, Callable[[], None]], key: int) -> None:
    table.pop(key, None)
