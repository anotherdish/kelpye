"""Typed Settings resolved through the Scope chain (ADR 0006)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from kelpye.interfaces.config.scope import Provenance, ScopePath, ScopeRef


class ConfigurationRefused(Exception):
    """A configuration write (ADR 0009: Setting values, Keymaps, Workspace
    Trust, enabled Plugins) was refused because its actor is an Agent
    Session or acts for one (``Registrar.child(..., agent_session=True)``).
    """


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
    - ``user_only``: only the user's config code (``system-init.py`` and
      ``init.py``) sets it; config files and other owners are ignored or
      refused (``SettingValues.set``). It keeps a Setting's every value in
      those two files, e.g. ``agent.scopes``.
    """

    name: str
    type: type[Any]
    default: T
    doc: str
    workspace: WorkspacePolicy = "trusted"
    code_only: bool = False
    user_only: bool = False
    validate: Callable[[Any], T] | None = None


@dataclass(frozen=True, slots=True)
class Resolved[T]:
    """A value plus where it came from.

    - ``shadowed``: lower-priority values that also exist, most specific first.
    - ``ignored``: config values that were held back: from a Workspace or
      Host config that the Setting's ``WorkspacePolicy`` doesn't allow, or
      from any config file for a ``code_only`` or ``user_only`` Setting.
    - ``keys``: for a Mapping value, where each key of ``value`` was set
      (``SettingValues.update``); None for other values.
    """

    value: T
    provenance: Provenance
    shadowed: tuple[Resolved[T], ...] = ()
    ignored: tuple[Resolved[T], ...] = ()
    keys: Mapping[str, Provenance] | None = None


class Settings(Protocol):
    def get[T](self, setting: Setting[T], at: ScopePath) -> T:
        """``resolve(setting, at).value``."""
        ...

    def resolve[T](self, setting: Setting[T], at: ScopePath) -> Resolved[T]:
        """Return the value from the most specific Scope in ``at`` that sets it.

        When several owners set it at the same Scope, the user wins
        (``init.py``, then user config files), then the Plugin or Extension
        that set it most recently. Only the ``user`` Plugin itself counts as
        the user, not its children. The losers are in ``shadowed``.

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
        """Validate and store the value. ``at`` defaults to the owner's
        Scope. A value set at a VIEW or BUFFER Scope is removed when that
        target closes.

        Validation is the same as for config files: ``validate`` if given,
        else ``isinstance(value, setting.type)``.

        Publishes ``SettingChanged`` if the effective value changes anywhere.
        Raises KeyError if ``setting`` isn't declared; ValueError if
        validation fails, if ``at`` names a target that isn't open or is a
        TYPE Scope (set values for a type through ``Registrar.at(T)``), or if
        the caller is an Extension instance setting its own Config Settings
        (see ``Extension``). Raises ConfigurationRefused when the actor is
        an Agent Session (ADR 0009): Setting values are configuration.
        Raises PermissionError for a ``user_only`` Setting unless the caller
        is the user's config code (``runtime/agent_scopes.py`` defines it);
        an Agent Session gets ConfigurationRefused first.
        """
        ...

    def update[K, V](
        self, setting: Setting[Mapping[K, V]], value: Mapping[K, V], *, at: ScopeRef | None = None
    ) -> None:
        """``set`` this owner's value at ``at`` to its current value (else
        the declared default) with ``value``'s keys added or replaced, so
        ``init.py`` can change single entries ``system-init.py`` set. The
        merged mapping is validated as a whole. ``Resolved.keys`` records
        where each key was set. Raises like ``set``, and TypeError for a
        Setting whose default isn't a Mapping.
        """
        ...

    def unset(self, setting: Setting[Any], *, at: ScopeRef | None = None) -> None:
        """Remove this owner's value. Raises like ``set``."""
        ...
