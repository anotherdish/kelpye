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
      It runs on each owner's own value when written (for a ``merge``
      Setting, that owner's partial value): a failing code write raises
      ValueError, a failing config value is left out.
      A merged fold is never validated again, so a ``merge`` validator
      bounds what one owner writes, never the whole, e.g. its size.
    - ``workspace``: see ``WorkspacePolicy``; None means ``"trusted"``. A
      Setting read only globally is never set by a directory file, so it
      must leave this None (ValueError otherwise). The core enforces it.
    - ``code_only``: the value can only be set from Python, never from
      config files. Use it for callables, e.g. ``ui.mode_line`` or
      ``editing.indent_function``.
    - ``user_only``: only the user's config code (the ``user`` Plugin
      running ``init.py``) sets it; config files and other owners are
      ignored or refused (``SettingValues.set``). It keeps a Setting's every
      value in that file, e.g. ``agent.permissions``.
    - ``merge``: the value folds every value in the stack rather than taking
      the first (``Settings.resolve``), so each owner adds or hides single
      keys or elements, e.g. ``commands.disabled``. ``default`` must be a
      frozenset or a Mapping (ValueError otherwise). Only code hides
      (``SettingValues.remove``, ``SettingValues.clear``): config files,
      Directory Config included, only add keys or elements, so a hostile
      repository can't re-enable what the user disabled.
    - ``tooling``: the value chooses a Buffer's tooling, so a View's or
      Buffer's value is read along its Provider path (``provider_path``):
      after its own directories come those of its effective Workspace's
      ``via``, so a file adopted from a project reads the project's value.
      Each directory's value still needs that directory's own trust. E.g.
      ``lsp.language_servers``.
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
    tooling: bool = False

    def __post_init__(self) -> None:
        if self.read_at == "global" and self.workspace is not None:
            raise ValueError(f"{self.name} is read only globally, so no directory file sets it; drop workspace=")
        if self.merge and not isinstance(self.default, (frozenset, Mapping)):
            raise ValueError(f"{self.name} merges, so its default must be a frozenset or a Mapping")


@dataclass(frozen=True, slots=True)
class Resolved[T]:
    """A value plus where it came from. A describe view lists ``stack``:
    its first entry set the value, the rest are shadowed.

    - ``value`` and ``provenance``: the effective value and its top entry's
      Provenance (the default's when the stack is empty). For a ``merge``
      Setting ``value`` is the fold of the whole stack.
    - ``stack``: every entry that set a value along the path, in stack
      order (see ``Layer``), top first, the declared default left out. Each
      entry is a Resolved holding what that owner or config file wrote at
      that Scope (for a ``merge`` Setting its partial value) with its own
      ``removed`` and ``cleared``; its own ``stack`` and ``ignored`` are
      empty.
    - ``ignored``: config values that were held back: from a directory file
      that the Setting's ``WorkspacePolicy`` or ``read_at`` doesn't allow,
      or from any config file for a ``code_only`` or ``user_only`` Setting.
    - ``keys``: where each key of a Mapping ``value`` was set (a merged
      value, or ``SettingValues.update``), or each element of a merged
      frozenset; None for other values.
    - ``removed``: the keys or elements hidden by tombstones
      (``SettingValues.remove``), each with the tombstone's Provenance: for
      a merged value, every tombstoned key it lacks (the topmost tombstone
      for each); for an entry of ``stack``, that owner's own tombstones.
      None when there are none.
    - ``cleared``: the Provenance of a ``SettingValues.clear``: for a
      merged value, the topmost one in the stack; for an entry of
      ``stack``, that owner's own. None when there is none.
    """

    value: T
    provenance: Provenance
    stack: tuple[Resolved[T], ...] = ()
    ignored: tuple[Resolved[T], ...] = ()
    keys: Mapping[Any, Provenance] | None = None
    removed: Mapping[Any, Provenance] | None = None
    cleared: Provenance | None = None


class Settings(Protocol):
    def get[T](self, setting: Setting[T], at: At = None) -> T:
        """``resolve(setting, at).value``."""
        ...

    def resolve[T](self, setting: Setting[T], at: At = None) -> Resolved[T]:
        """Resolve ``setting`` from its stack: every value set at a Scope on
        ``at``'s path (see ``At``) cut to ``setting.read_at``, ordered by
        Scope, then Layer, then Plugin rank (see ``Layer``), with the
        declared default (Layer ``"default"``, ``provenance.scope`` None,
        ``source`` the declaring owner) at the bottom. Raises KeyError if
        ``setting`` isn't declared.

        The value is the first in the stack. The order never depends on
        when values were written: a Plugin enabled later beats an earlier
        one even if the earlier one writes again afterwards.

        A ``merge`` Setting folds the whole stack, every Scope and Layer,
        key by key for a Mapping and element by element for a frozenset:
        an entry higher in the stack wins a key, a tombstone
        (``SettingValues.remove``) hides its key or element from every
        entry below it, and a ``SettingValues.clear`` hides every key or
        element below it, the default included in both. A Mapping's keys are ordered
        by the entry that supplied them, top first. ``provenance`` is the
        top entry's (the default's if none), ``keys`` says where each key or
        element came from and ``removed`` what tombstones hid.
        """
        ...

    def declared(self) -> Sequence[Setting[Any]]: ...

    def find(self, name: str) -> Setting[Any] | None: ...


class SettingValues(Protocol):
    """The writing side of a Registrar (``Registrar.values``). Values are
    written at the Registrar's own Scope; to write elsewhere, use
    ``Registrar.in_scope(target).values``.

    Each owner holds at most one value per Setting and Scope, in its
    owner's ``Layer``. Values are tracked by owner and removed when the
    owner is unloaded or detached. For a ``merge`` Setting an owner's value
    is partial: the keys or elements it adds, plus the tombstones it wrote
    (``remove``, ``clear``). Only code writes tombstones; config files only
    add values.
    """

    def set[T](self, setting: Setting[T], value: T) -> None:
        """Validate and store this owner's value, replacing its previous
        one (for a ``merge`` Setting, its partial value and ``remove``
        tombstones; a ``clear`` stays). A
        value set at a VIEW or BUFFER Scope is removed when that target
        closes.

        Validation is the same as for config files: ``validate`` if given,
        else ``isinstance(value, setting.type)``, on this owner's value
        alone (see ``Setting``).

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
        user's config code, the ``system`` or ``user`` owner
        (``runtime/agent_permissions.py`` defines it); an Agent Session gets
        ConfigurationRefused first.
        """
        ...

    def update[K, V](self, setting: Setting[Mapping[K, V]], value: Mapping[K, V]) -> None:
        """Add or replace single keys of a ``merge`` Mapping Setting over
        everything below: this owner's value here becomes its current value
        (else an empty Mapping, never the declared default or another
        owner's value) with ``value``'s keys added or replaced, and their
        tombstones dropped; a ``clear`` stays. ``Resolved.keys`` records
        where each key was set. Raises like ``set``, and TypeError for a
        Setting that doesn't merge or whose default isn't a Mapping (use
        ``set`` to replace a whole value).
        """
        ...

    def remove(self, setting: Setting[Any], *keys: Any) -> None:
        """Write tombstones for ``keys`` (Mapping keys or frozenset
        elements) into this owner's value of a ``merge`` Setting here: they
        leave this owner's value and are hidden from every entry below it in
        the stack, the declared default included, e.g. ``init.py`` dropping
        one rule a Plugin's preset added. A later ``set`` or ``update`` of
        the key, or ``unset``, drops the tombstone. Raises like ``set``, and
        TypeError for a Setting that doesn't merge.
        """
        ...

    def clear(self, setting: Setting[Any]) -> None:
        """Hide every key or element below this owner's value of a
        ``merge`` Setting here, the declared default included, and drop
        this owner's own keys, elements and tombstones: the fold starts
        from nothing at this owner. Later ``set``, ``update`` or ``remove``
        calls by the same owner add on top and keep the clear; ``unset``
        drops it. Entries above this owner still apply.

        Use it to replace a merged value whole, e.g. to lock agents down:
        ``clear(AGENT_PERMISSIONS)`` then ``update`` with your own rules,
        since ``{Glob("*"): "deny"}`` alone doesn't beat the named allows below
        it. Raises like ``set``, and TypeError for a Setting that doesn't
        merge.
        """
        ...

    def unset(self, setting: Setting[Any]) -> None:
        """Remove this owner's value, tombstones and ``clear`` included.
        Raises like ``set``."""
        ...
