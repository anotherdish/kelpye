"""Open Scope targets and the one cleanup primitive (WP1, runtime kernel).

``own(owner, scope, release)`` ties ``release`` to the owner and, for a Scope
with a target (VIEW, BUFFER, WORKSPACE, HOST), to that target. A TYPE
Scope is always open, like USER: what is registered at a Buffer Type that
isn't registered yet waits there, and no path holds it until it is. Whichever goes
away first runs ``release`` once and unlinks it from the other. Every
registration in the core goes through it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from itertools import count

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import DEFAULT, USER, ScopeKind, ScopePath, ScopeRef

log = logging.getLogger("kelpye.core")

_GLOBAL: ScopePath = (USER, DEFAULT)


class ScopeTargets:
    def __init__(self, type_lineage: Callable[[str], tuple[ScopeRef, ...]]) -> None:
        self._type_lineage = type_lineage  # a Buffer Type's TYPE Scopes, by name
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
        return ref.kind in (ScopeKind.TYPE, ScopeKind.USER, ScopeKind.DEFAULT) or ref in self._paths

    def path_of(self, ref: ScopeRef) -> ScopePath:
        if ref.kind is ScopeKind.USER:
            return _GLOBAL
        if ref.kind is ScopeKind.DEFAULT:
            return (DEFAULT,)
        if ref.kind is ScopeKind.TYPE:
            return (*self._type_lineage(ref.key), USER, DEFAULT)
        path = self._paths.get(ref)
        # A closed target keeps a minimal path, so late lookups can't fail.
        return path() if path is not None else (ref, USER, DEFAULT)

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
