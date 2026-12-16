"""Typed Settings resolved through the Scope chain (CONTEXT.md)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from typing import Any, Literal, Protocol

from kelpye.interfaces.config.scope import At, Provenance


class ConfigurationRefused(Exception):
    """A write to the Configuration (CONTEXT.md: Setting values, Keymaps,
    Workspace Trust, enabled Plugins) was refused because its actor is an
    Agent Session or acts for one (``Registrar.child(..., agent_session=True)``).
    """


type WorkspacePolicy = Literal["never", "trusted", "always"]
"""Whether a directory's ``.kelpye/settings.toml`` may set a Setting:

- ``"never"``: only the user and Plugins can set it.
- ``"trusted"``: only a directory whose Workspace is trusted.
- ``"always"``: any directory. Use it only for values that are harmless
  whatever a hostile repository sets them to.

A directory's Workspace is its nearest ancestor (itself included) that
holds a ``workspace.markers`` entry, open or not, or that was opened
explicitly as a Workspace; that Workspace's trust applies. A directory with no such ancestor
is untrusted.
"""


type ReadAt = Literal["global", "directory", "buffer", "view"]
"""Where a Setting is read, which bounds the Scopes it may be set at:

- ``"global"``: GLOBAL only.
- ``"directory"``: DIRECTORY and GLOBAL, exactly what ``at=Location``
  reads. For Settings read at a place on a Host, such as a search root.
- ``"buffer"``: BUFFER, DIRECTORY, BUFFER_TYPE and GLOBAL.
- ``"view"``: every Scope.
"""


@dataclass(frozen=True, slots=True)
class Setting[T]:
    """A Setting's declaration. ``name`` is dotted and namespaced by its
    owner, e.g. ``"python.indent"``.

    - ``read_at``: see ``ReadAt``. Required, so every declaration says it.
    - ``validate`` parses a config value and returns it, or raises ValueError.
      Without it, config values are checked with ``isinstance(value, type)``.
    - ``workspace``: see ``WorkspacePolicy``; None means ``"trusted"``. A
      Setting read only globally is never set by a directory file, so it
      must leave this None (ValueError otherwise). The core enforces it.
    - ``code_only``: the value can only be set from Python, never from
      config files. Use it for callables, e.g. ``ui.mode_line`` or
      ``editing.indent_function``.
    - ``user_only``: only the user's config code (``system-init.py`` and
      ``init.py``) sets it; config files and other owners are ignored or
      refused (``SettingValues.set``). It keeps a Setting's every value in
      those two files, e.g. ``agent.permissions``.
    - ``merge``: the value is a merge of every Scope's winning value along
      the path (``Settings.resolve``) rather than the innermost one, e.g.
      for ``commands.disabled``. ``default`` must be a frozenset or a
      Mapping (ValueError otherwise).
    """

    name: str
    type: type[Any]
    default: T
    doc: str
    _: KW_ONLY
    read_at: ReadAt
    workspace: WorkspacePolicy | None = None
    code_only: bool = False
    user_only: bool = False
    validate: Callable[[Any], T] | None = None
    merge: bool = False

    def __post_init__(self) -> None:
        if self.read_at == "global" and self.workspace is not None:
            raise ValueError(f"{self.name} is read only globally, so no directory file sets it; drop workspace=")
        if self.merge and not isinstance(self.default, (frozenset, Mapping)):
            raise ValueError(f"{self.name} merges, so its default must be a frozenset or a Mapping")


@dataclass(frozen=True, slots=True)
class Resolved[T]:
    """A value plus where it came from.

    - ``shadowed``: lower-priority values that also exist, most specific first.
    - ``ignored``: config values that were held back: from a directory file
      that the Setting's ``WorkspacePolicy`` or ``read_at`` doesn't allow,
      or from any config file for a ``code_only`` or ``user_only`` Setting.
    - ``keys``: where each key of a Mapping ``value`` was set (a merged
      value, or ``SettingValues.update``), or each element of a merged
      frozenset; None for other values.
    """

    value: T
    provenance: Provenance
    shadowed: tuple[Resolved[T], ...] = ()
    ignored: tuple[Resolved[T], ...] = ()
    keys: Mapping[Any, Provenance] | None = None


class Settings(Protocol):
    def get[T](self, setting: Setting[T], at: At = None) -> T:
        """``resolve(setting, at).value``."""
        ...

    def resolve[T](self, setting: Setting[T], at: At = None) -> Resolved[T]:
        """Return the value from the most specific Scope on ``at``'s path
        (see ``At``), cut to ``setting.read_at``, that sets it.

        When several owners set it at the same Scope, the user wins
        (``init.py``, then user config files), then the Plugin or Extension
        that set it most recently. Only the ``user`` Plugin itself counts as
        the user, not its children. The losers are in ``shadowed``.

        If none does, return the declared default (``provenance.scope`` is
        None, ``source`` the declaring owner). Raises KeyError if
        ``setting`` isn't declared.

        A ``merge`` Setting's value merges each Scope's winning value
        (picked as above) along the cut path with the default as the base,
        innermost first: a frozenset is their union; a Mapping has every
        key, an inner Scope's value for a key winning, ordered innermost
        Scope's keys first. ``provenance`` is the innermost winning value's
        (the default's if none), ``shadowed`` the other Scopes' winners
        and same-Scope losers, and ``keys`` says where each element or key
        came from.
        """
        ...

    def declared(self) -> Sequence[Setting[Any]]: ...

    def find(self, name: str) -> Setting[Any] | None: ...


class SettingValues(Protocol):
    """The writing side of a Registrar (``Registrar.values``). Values are
    written at the Registrar's own Scope; to write elsewhere, use
    ``Registrar.at(target).values``.

    Values are tracked by owner and removed when the owner is unloaded or
    detached.
    """

    def set[T](self, setting: Setting[T], value: T) -> None:
        """Validate and store the value. A value set at a VIEW or BUFFER
        Scope is removed when that target closes.

        Validation is the same as for config files: ``validate`` if given,
        else ``isinstance(value, setting.type)``.

        Publishes ``SettingChanged`` if the effective value changes anywhere.
        Raises KeyError if ``setting`` isn't declared; ValueError if
        validation fails, if this Scope's target has closed, if this Scope
        is a level ``setting.read_at`` never reads (the message names the
        Setting, its ``read_at`` and its declarer), or if the caller is an
        Extension instance setting its own Config Settings (see
        ``Extension``). Raises ConfigurationRefused when the actor is an
        Agent Session: Setting values are Configuration, except the one
        exception in ``ui/chrome.py`` (``AGENT_SETTINGS`` at the Scope of a
        View the session owns). Raises
        PermissionError for a ``user_only`` Setting unless the caller is the
        user's config code (``runtime/agent_permissions.py`` defines it); an
        Agent Session gets ConfigurationRefused first.
        """
        ...

    def update[K, V](self, setting: Setting[Mapping[K, V]], value: Mapping[K, V]) -> None:
        """``set`` this owner's value here to its current value (else
        the declared default) with ``value``'s keys added or replaced, so
        ``init.py`` can change single entries ``system-init.py`` set. The
        merged mapping is validated as a whole. ``Resolved.keys`` records
        where each key was set. Raises like ``set``, and TypeError for a
        Setting whose default isn't a Mapping.
        """
        ...

    def unset(self, setting: Setting[Any]) -> None:
        """Remove this owner's value. Raises like ``set``."""
        ...
