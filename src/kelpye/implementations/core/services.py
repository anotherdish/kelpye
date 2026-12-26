"""Service stacks per interface class and Scope.

At one Scope the newest provider wins; when it goes away the one it replaced
is back. Lookup walks a Scope path, most specific first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner
from kelpye.implementations.core.scopes import ScopeTable, refuse_view_types
from kelpye.interfaces.config.scope import Provenance, Scope, ScopePath
from kelpye.interfaces.runtime.service import ServiceUnavailable

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


@dataclass(eq=False, slots=True)
class _Provider:
    impl: Any
    owner: Owner
    scope: Scope


class Services:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._stacks: dict[type, ScopeTable[_Provider]] = {}

    def provide(self, interface: type, impl: Any, owner: Owner, scope: Scope) -> None:
        """Push a provider. Checks on ``interface`` and ``impl`` are the Registrar's."""
        refuse_view_types(scope, "a Service")
        entry = _Provider(impl, owner, scope)
        table = self._stacks.get(interface) or ScopeTable()

        def release() -> None:
            table.remove(scope, entry)
            if not any(table.scopes()) and self._stacks.get(interface) is table:
                del self._stacks[interface]  # a Reload drops the class

        self.core.scopes.own(owner, scope, release)  # raises for a closed target, before anything is kept
        self._stacks[interface] = table
        table.add(scope, entry)

    def _find(self, interface: type, path: ScopePath) -> _Provider | None:
        table = self._stacks.get(interface)
        found = table.along(path) if table is not None else ()
        return found[0][1][-1] if found else None

    def get(self, interface: type, path: ScopePath) -> Any:
        found = self._find(interface, path)
        if found is None:
            raise ServiceUnavailable(interface)
        return found.impl

    def provider(self, interface: type, path: ScopePath) -> tuple[Any, Owner] | None:
        """The Service and whose it is, for core code that calls it unasked."""
        found = self._find(interface, path)
        return (found.impl, found.owner) if found is not None else None

    def provenance(self, interface: type, path: ScopePath) -> Provenance | None:
        found = self._find(interface, path)
        return Provenance(found.owner.name, found.scope) if found is not None else None
