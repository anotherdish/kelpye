"""Typed Settings resolved through the Scope chain (ADR 0006)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pye.interfaces.config.scope import Provenance, ScopePath, ScopeRef


type WorkspacePolicy = Literal["never", "trusted", "always"]
"""Whether a Workspace's or Host's config file may set a Setting:

- ``"never"``: only the user and Plugins can set it.
- ``"trusted"``: only once the Workspace is trusted (the default).
- ``"always"``: any Workspace. Use it only for values that are harmless
  whatever a hostile repository sets them to.
"""


@dataclass(frozen=True, slots=True)
class Setting[T]:
    """A Setting's declaration. ``name`` is dotted and namespaced by its
    owner, e.g. ``"python.indent"``.

    - ``validate`` parses a config value and returns it, or raises ValueError.
      Without it, config values are checked with ``isinstance(value, type)``.
    - ``workspace``: see ``WorkspacePolicy``. The core enforces it.
    - ``code_only``: the value can only be set from Python, never from
      config files. Use it for callables, e.g. ``ui.mode_line`` or
      ``editing.indent_function``.
    """

    name: str
    type: type[Any]
    default: T
    doc: str
    workspace: WorkspacePolicy = "trusted"
    code_only: bool = False
    validate: Callable[[Any], T] | None = None


@dataclass(frozen=True, slots=True)
class Resolved[T]:
    """A value plus where it came from.

    - ``shadowed``: lower-priority values that also exist, most specific first.
    - ``ignored``: values that were held back because they came from an
      Workspace that the Setting's ``WorkspacePolicy`` doesn't allow.
    """

    value: T
    provenance: Provenance
    shadowed: tuple[Resolved[T], ...] = ()
    ignored: tuple[Resolved[T], ...] = ()


class Settings(Protocol):
    def get[T](self, setting: Setting[T], at: ScopePath) -> T:
        """``resolve(setting, at).value``."""
        ...

    def resolve[T](self, setting: Setting[T], at: ScopePath) -> Resolved[T]:
        """Return the value from the most specific Scope in ``at`` that sets it.

        When several owners set it at the same Scope, the user wins
        (``init.py``, then user config files), then the Plugin or Extension
        that set it most recently. The losers are in ``shadowed``.

        If none does, return the declared default (DEFAULT Scope, with
        ``source`` set to the declaring owner). Raises KeyError if
        ``setting`` isn't declared.
        """
        ...

    def declared(self) -> Sequence[Setting[Any]]: ...

    def find(self, name: str) -> Setting[Any] | None: ...


class SettingValues(Protocol):
    """The writing side, given to a Plugin or Extension for its own Scope.

    Values are tracked by owner and removed when the owner is unloaded or detached.
    """

    def set[T](self, setting: Setting[T], value: T, *, at: ScopeRef | None = None) -> None:
        """Validate and store the value. ``at`` defaults to the owner's Scope.

        Publishes ``SettingChanged`` if the effective value changes anywhere.
        Raises ValueError if validation fails.
        """
        ...

    def unset(self, setting: Setting[Any], *, at: ScopeRef | None = None) -> None: ...
