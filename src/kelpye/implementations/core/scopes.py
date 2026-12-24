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
from typing import TYPE_CHECKING, cast

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import (
    GLOBAL,
    GLOBAL_PATH,
    At,
    BufferScope,
    DirectoryScope,
    Scope,
    ScopePath,
    ViewScope,
    directory,
)
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.text.buffer_type import BufferType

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


def path_of_at(at: At) -> ScopePath:
    """``At`` as a Scope path (``config/scope.py``)."""
    if at is None:
        return GLOBAL_PATH
    if isinstance(at, Location):
        return (*directories(at), GLOBAL)
    if isinstance(at, BufferType):
        return (*at.lineage, GLOBAL)
    if isinstance(at, Activity):
        return (at, GLOBAL)
    scope = getattr(at, "scope", None)
    if not isinstance(scope, tuple):
        raise TypeError(f"at takes a View, Buffer, Location, BufferType, Activity or None, not {type(at).__name__}")
    return scope


def provider_path(at: At) -> ScopePath:
    """``at``'s path for finding Providers: a View's or Buffer's own
    directories, then those of its ``workspace_binding.via`` not already
    on it, then the rest of its path. So tooling registered at the root of
    the Workspace serving a Buffer (a language server's) answers a file
    adopted from it. Any other ``at``, or a Buffer whose ``via`` is its own
    directory, gives ``path_of_at(at)``."""
    path = path_of_at(at)
    if not isinstance(path[0], _HAS_TARGET):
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


class ScopeTargets:
    def __init__(self, type_lineage: Callable[[BufferType], tuple[BufferType, ...]]) -> None:
        self._type_lineage = type_lineage  # the registered lineage of a Buffer Type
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

    def is_open(self, ref: Scope) -> bool:
        return not isinstance(ref, _HAS_TARGET) or ref in self._paths

    def path_of(self, ref: Scope) -> ScopePath:
        """The Scope path from ``ref`` to GLOBAL."""
        if ref == GLOBAL:
            return GLOBAL_PATH
        if isinstance(ref, BufferType):
            return (*self._type_lineage(ref), GLOBAL)
        if isinstance(ref, DirectoryScope):
            return (*directories(ref.location), GLOBAL)
        if isinstance(ref, Activity):
            return (ref, GLOBAL)
        path = self._paths.get(ref)
        # A closed target keeps a minimal path, so late lookups can't fail.
        return path() if path is not None else (ref, GLOBAL)

    def own(self, owner: Owner | None, scope: Scope, release: Callable[[], object]) -> Callable[[], None]:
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
