"""Service stacks per (interface class, Scope) (WP1, runtime kernel; ADR 0011).

At one Scope the newest provider wins; when it goes away the one it replaced
is back. Lookup walks a Scope path, most specific first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import Provenance, ScopePath, ScopeRef
from kelpye.interfaces.runtime.service import ServiceUnavailable

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


@dataclass(eq=False, slots=True)
class _Provider:
    impl: Any
    owner: Owner
    scope: ScopeRef


class Services:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._stacks: dict[tuple[type, ScopeRef], list[_Provider]] = {}

    def provide(self, interface: type, impl: Any, owner: Owner, scope: ScopeRef) -> None:
        """Push a provider. Checks on ``interface`` and ``impl`` are the Registrar's."""
        entry = _Provider(impl, owner, scope)
        stack = self._stacks.setdefault((interface, scope), [])
        stack.append(entry)

        def release() -> None:
            stack.remove(entry)
            if not stack:
                self._stacks.pop((interface, scope), None)

        self.core.scopes.own(owner, scope, release)

    def _find(self, interface: type, path: ScopePath) -> _Provider | None:
        for ref in path:
            stack = self._stacks.get((interface, ref))
            if stack:
                return stack[-1]
        return None

    def get(self, interface: type, path: ScopePath) -> Any:
        found = self._find(interface, path)
        if found is None:
            raise ServiceUnavailable(interface)
        return found.impl

    def provider(self, interface: type, path: ScopePath) -> Provenance | None:
        found = self._find(interface, path)
        return Provenance(found.owner.name, found.scope) if found is not None else None
