"""Services: typed objects one Plugin or Extension provides for others to
call (ADR 0011). Provided and looked up through ``Registrar``.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ServiceKey[T]:
    """Names a Service whose provider implements ``T``, usually a Protocol.

    Keys match by ``name``, not by object identity, so a consumer may
    declare its own key and Protocol instead of importing the provider's,
    and keys still match after the provider reloads. ``T`` is for the type
    checker only; nothing checks it at run time.

    ``name`` is ``[a-z0-9.-]+`` and starts with the providing Plugin's
    name, e.g. ``ServiceKey[CallHierarchy]("lsp.call-hierarchy")``.
    """

    name: str


class ServiceUnavailable(LookupError):
    """Nothing provides the key along the Scope path right now."""

    def __init__(self, key: str) -> None:
        super().__init__(f"no provider for service {key!r}")
        self.key = key
