"""Services: objects one Plugin or Extension provides for others to call,
keyed by the abstract class they implement (ADR 0011). Provided and looked
up through ``Registrar``.
"""

from __future__ import annotations


def interface_name(interface: type) -> str:
    """``module.qualname``, how describe commands and errors name an interface."""
    return f"{interface.__module__}.{interface.__qualname__}"


class ServiceUnavailable(LookupError):
    """Nothing provides ``interface`` along the Scope path right now."""

    def __init__(self, interface: type) -> None:
        super().__init__(f"no provider for service {interface_name(interface)!r}")
        self.interface = interface
