"""Open Scope targets, Scope paths and the one cleanup primitive.

``own(owner, scope, release)`` ties ``release`` to the owner and, for a Scope
with a target (VIEW, BUFFER), to that target. DIRECTORY, BUFFER_TYPE,
ACTIVITY and GLOBAL Scopes are always open: what is registered at a Buffer
Type that isn't registered yet, or an Activity with no live run, waits there,
and no path holds it until it is; what is registered at a directory applies
to whatever comes to be under it.
Whichever goes away first runs ``release`` once and unlinks it from the
other. Every registration in the core goes through it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import lru_cache
from itertools import count

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, At, ScopeKind, ScopePath, ScopeRef, directory
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.text.buffer_type import BufferType

log = logging.getLogger("kelpye.core")

_ALWAYS_OPEN = frozenset({ScopeKind.DIRECTORY, ScopeKind.BUFFER_TYPE, ScopeKind.ACTIVITY, ScopeKind.GLOBAL})


@lru_cache(maxsize=4096)
def directories(dir: Location) -> ScopePath:
    """The DIRECTORY Scopes of ``dir`` and every ancestor, innermost first,
    ending at its Host's root."""
    return tuple(directory(dir.host, p) for p in (dir.path, *dir.path.parents))


def path_of_at(at: At) -> ScopePath:
    """``At`` as a Scope path (``config/scope.py``)."""
    if at is None:
        return GLOBAL_PATH
    if isinstance(at, Location):
        return (*directories(at), GLOBAL)
    if isinstance(at, BufferType):
        return (*(t.scope for t in at.lineage), GLOBAL)
    if isinstance(at, Activity):
        return (at.scope, GLOBAL)
    scope = getattr(at, "scope", None)
    if not isinstance(scope, tuple):
        raise TypeError(f"at takes a View, Buffer, Location, BufferType, Activity or None, not {type(at).__name__}")
    return scope


def location_of(ref: ScopeRef) -> Location:
    """The directory a DIRECTORY Scope names."""
    return Location.parse(ref.key)


class ScopeTargets:
    def __init__(self, type_lineage: Callable[[str], tuple[ScopeRef, ...]]) -> None:
        self._type_lineage = type_lineage  # a Buffer Type's BUFFER_TYPE Scopes, by name
        self._paths: dict[ScopeRef, Callable[[], ScopePath]] = {}
        self._releases: dict[ScopeRef, dict[int, Callable[[], None]]] = {}
        self._seq = count()

    def open(self, ref: ScopeRef, path: Callable[[], ScopePath]) -> None:
        """Register a target. ``path`` gives its current Scope path."""
        self._paths[ref] = path
        self._releases.setdefault(ref, {})

    def close(self, ref: ScopeRef) -> None:
        """Run every release tied to ``ref``, newest first. Idempotent."""
        self._paths.pop(ref, None)
        releases = self._releases.pop(ref, {})
        while releases:
            _, release = releases.popitem()
            try:
                release()
            except Exception:  # noqa: BLE001 - one failed release must not stop cleanup
                log.exception("cleanup for scope %s failed", ref)

    def is_open(self, ref: ScopeRef) -> bool:
        return ref.kind in _ALWAYS_OPEN or ref in self._paths

    def path_of(self, ref: ScopeRef) -> ScopePath:
        """The Scope path from ``ref`` to GLOBAL."""
        if ref.kind is ScopeKind.GLOBAL:
            return GLOBAL_PATH
        if ref.kind is ScopeKind.BUFFER_TYPE:
            return (*self._type_lineage(ref.key), GLOBAL)
        if ref.kind is ScopeKind.DIRECTORY:
            return (*directories(location_of(ref)), GLOBAL)
        if ref.kind is ScopeKind.ACTIVITY:
            return (ref, GLOBAL)
        path = self._paths.get(ref)
        # A closed target keeps a minimal path, so late lookups can't fail.
        return path() if path is not None else (ref, GLOBAL)

    def own(self, owner: Owner | None, scope: ScopeRef, release: Callable[[], object]) -> Callable[[], None]:
        """Tie ``release`` to ``owner`` and to ``scope``'s target. Returns
        ``untrack``, for something that went away by itself. Raises
        ValueError if ``scope`` names a target that isn't open.
        """
        if not self.is_open(scope):
            raise ValueError(f"{scope} isn't open")
        done = False
        untrack_owner: Callable[[], None] = _noop
        untrack_target: Callable[[], None] = _noop

        def untrack() -> None:
            nonlocal done
            done = True
            untrack_owner()
            untrack_target()

        def fire() -> None:
            if done:
                return
            untrack()
            release()

        if scope in self._releases:
            key = next(self._seq)
            table = self._releases[scope]
            table[key] = fire

            def forget() -> None:
                table.pop(key, None)

            untrack_target = forget
        if owner is not None:
            untrack_owner = owner.track(fire)
        return untrack


def _noop() -> None:
    return None
