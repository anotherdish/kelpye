"""Setting declarations, values, config values, policy and ``SettingChanged``.

Reads go along a Scope path cut to the Setting's ``read_at``; writes are
refused at a level ``read_at`` never reads. Directory config files are
loaded by ``workspaces`` through ``set_config`` and count subject to each
Setting's Workspace Policy (off-only for ``{ext}.enabled``) and the trust
of the directory's Workspace.

Each Scope holds one entry per owner and config file, ordered into the
stack by Layer and rank (``SettingsStore.rank``); a ``merge`` Setting folds
the whole stack (``_fold``), where tombstones and clears hide what is below.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import count
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.geometry import owners_of
from kelpye.implementations.core.owners import STACK_ORDER, Owner, check_configuration_write, config_file, running
from kelpye.interfaces import core_settings
from kelpye.implementations.core.scopes import ScopeTable, refuse_view_types
from kelpye.interfaces.config.scope import (
    GLOBAL,
    At,
    BufferScope,
    DirectoryScope,
    GlobalScope,
    Provenance,
    Scope,
    ScopePath,
    ViewScope,
)
from kelpye.interfaces.config.settings import ReadAt, Resolved, Setting
from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.events import SettingChanged
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.chrome import AGENT_SETTINGS
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.settings")

_seq = count()

READS: dict[ReadAt, frozenset[type[Scope]]] = {
    "global": frozenset({GlobalScope}),
    "directory": frozenset({DirectoryScope, GlobalScope}),
    "buffer": frozenset({BufferScope, DirectoryScope, BufferType, GlobalScope}),
    "view": frozenset({ViewScope, BufferScope, DirectoryScope, BufferType, ViewType, GlobalScope}),
}
"""The Scope kinds each ``ReadAt`` reads, and so the only ones it may be set at,
alone or together.
None reads an Activity's Scope (runtime/activity.py)."""


@dataclass(eq=False, slots=True)
class _Entry:
    """One owner's value of one Setting at one Scope. For a ``merge``
    Setting ``value`` is partial: the keys or elements this owner adds,
    with its tombstones in ``removed`` and its ``clear`` in ``cleared``."""

    owner: Owner
    value: Any
    provenance: Provenance  # of its latest write
    rank: tuple[int, ...]  # its place in a Scope's stack (``SettingsStore.rank``)
    keys: dict[Any, Provenance] | None = None  # where each key or element was set
    removed: dict[Any, Provenance] = field(default_factory=dict)
    cleared: Provenance | None = None


@dataclass(eq=False, slots=True)
class _ConfigEntry:
    source: str  # the config file, e.g. "/ws/.kelpye/settings.toml"
    raw: Any
    seq: int = field(default_factory=lambda: next(_seq))


@dataclass(slots=True)
class _Declared:
    setting: Setting[Any]
    owner: Owner | None
    off_only: bool = False  # any directory file may set it to False, as for ``{ext}.enabled``
    extension: bool = False  # an Extension's Config or ``enabled``


def validate(setting: Setting[Any], value: Any) -> Any:
    """``validate`` if given, else ``isinstance(value, setting.type)``."""
    if setting.validate is not None:
        return setting.validate(value)
    if setting.type is float and isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, setting.type):
        raise ValueError(f"{setting.name} needs a {setting.type.__name__}, not {type(value).__name__}")
    return value


class SettingsStore:
    """Implements ``Settings``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._declared: dict[str, _Declared] = {}
        self._set: dict[str, ScopeTable[_Entry | _ConfigEntry]] = {}
        """Each Setting's values, from code and config files."""

    def _at(self, name: str, scope: Scope) -> Sequence[_Entry | _ConfigEntry]:
        table = self._set.get(name)
        return table.at(scope) if table is not None else ()

    def _table(self, name: str) -> ScopeTable[_Entry | _ConfigEntry]:
        table = self._set.get(name)
        if table is None:
            table = self._set[name] = ScopeTable()
        return table

    # --- declarations ----------------------------------------------------------

    def declare(self, setting: Setting[Any], owner: Owner | None, *, off_only: bool = False,
                extension: bool = False) -> None:
        """``off_only``: a directory file whose Workspace is untrusted may
        set the Setting only to False (``{ext}.enabled``). ``extension``: an
        Extension reads it, so it can't be set at a View Type.
        """
        if not isinstance(setting, Setting):
            raise TypeError("declare_setting needs a Setting")
        if setting.name in self._declared:
            raise ValueError(f"Setting {setting.name!r} is already declared")
        decl = _Declared(setting, owner, off_only, extension)
        self._declared[setting.name] = decl

        def release() -> None:
            if self._declared.get(setting.name) is decl:
                del self._declared[setting.name]

        if owner is not None:
            self.core.scopes.own(owner, GLOBAL, release)

    def declared(self) -> list[Setting[Any]]:
        return [d.setting for d in self._declared.values()]

    def declared_by(self, plugin: str) -> list[Setting[Any]]:
        """The Settings ``plugin``'s owners declared, for plugins-show."""
        return [d.setting for d in self._declared.values() if d.owner is not None and d.owner.plugin == plugin]

    def find(self, name: str) -> Setting[Any] | None:
        d = self._declared.get(name)
        return d.setting if d is not None else None

    def _declaration(self, setting: Setting[Any]) -> _Declared:
        d = self._declared.get(setting.name)
        if d is None:
            raise KeyError(setting.name)
        return d

    # --- reading -------------------------------------------------------------------

    def get[T](self, setting: Setting[T], at: At = None) -> T:
        return self.resolve(setting, at).value

    def resolve[T](self, setting: Setting[T], at: At = None) -> Resolved[T]:
        return self.resolve_path(setting, self.core.scopes.provider_path(at) if setting.tooling
                                 else self.core.scopes.path_of(at))

    def get_path[T](self, setting: Setting[T], path: ScopePath) -> T:
        return self.resolve_path(setting, path).value

    def resolve_path[T](self, setting: Setting[T], path: ScopePath) -> Resolved[T]:
        """``resolve`` along a Scope path the core already has, cut to
        ``setting.read_at``. Config values at the levels cut away are
        reported as ``ignored``."""
        decl = self._declaration(setting)
        reads = READS[decl.setting.read_at]
        stack: list[Resolved[T]] = []
        ignored: list[Resolved[T]] = []
        table = self._set.get(setting.name)
        for ref, entries in table.along(path) if table is not None else ():
            if all(type(m) in reads for m in ref.members):
                stack.extend(self._stack_at(decl, ref, entries, ignored))
            else:
                ignored.extend(_resolved(v, self._config_provenance(c, ref))
                               for c, v in self._config_values(decl.setting, entries))
        if decl.setting.merge:
            return self._fold(decl, stack, tuple(ignored))
        if stack:
            top = stack[0]
            return Resolved(top.value, top.provenance, tuple(stack), tuple(ignored), top.keys)
        default = decl.setting.default
        provenance = self._default_provenance(decl)
        return Resolved(default, provenance, (), tuple(ignored), _keys(default, provenance))

    def _fold(self, decl: _Declared, stack: list[Resolved[Any]], ignored: tuple[Resolved[Any], ...]) -> Resolved[Any]:
        """A ``merge`` Setting: the whole stack folded top first, over the
        default; tombstones and clears hide what is below them."""
        default = decl.setting.default
        default_provenance = self._default_provenance(decl)
        merged: dict[Any, Any] = {}
        keys: dict[Any, Provenance] = {}
        hidden: dict[Any, Provenance] = {}  # tombstones seen so far, the topmost for each key
        cleared: Provenance | None = None

        def add(value: Any, value_keys: Mapping[Any, Provenance] | None, provenance: Provenance) -> None:
            items = value.items() if isinstance(value, Mapping) else ((e, None) for e in value)
            for k, v in items:
                if k not in keys and k not in hidden:
                    merged[k] = v
                    keys[k] = value_keys.get(k, provenance) if value_keys is not None else provenance

        for entry in stack:
            add(entry.value, entry.keys, entry.provenance)
            for k, p in (entry.removed or {}).items():
                hidden.setdefault(k, p)
            if entry.cleared is not None:
                cleared = entry.cleared
                break
        else:
            add(default, None, default_provenance)
        value: Any = MappingProxyType(merged) if isinstance(default, Mapping) else frozenset(merged)
        removed = {k: p for k, p in hidden.items() if k not in keys}
        provenance = stack[0].provenance if stack else default_provenance
        return Resolved(value, provenance, tuple(stack), ignored, keys, removed or None, cleared)

    @staticmethod
    def _default_provenance(decl: _Declared) -> Provenance:
        return Provenance(decl.owner.name if decl.owner is not None else "core", None, layer="default")

    @staticmethod
    def _config_provenance(c: _ConfigEntry, ref: Scope) -> Provenance:
        return Provenance(c.source, ref, layer="workspace")

    def setter(self, setting: Setting[Any], at: At) -> Owner | None:
        """The owner whose code value of ``setting`` is in effect at ``at``,
        or None when the value comes from config or the default. Code-only
        Setting callables (mode line, view title) run as this owner.
        """
        resolved = self.resolve(setting, at)
        if resolved.provenance.scope is None:
            return None
        for e in self._at(setting.name, resolved.provenance.scope):
            if isinstance(e, _Entry) and e.provenance is resolved.provenance:
                return e.owner
        return None

    @staticmethod
    def _config_values(setting: Setting[Any], entries: Sequence[_Entry | _ConfigEntry]) -> list[tuple[_ConfigEntry, Any]]:
        """The config values among ``entries`` that pass validation."""
        out = []
        for c in entries:
            if not isinstance(c, _ConfigEntry):
                continue
            try:
                out.append((c, validate(setting, c.raw)))
            except (ValueError, TypeError):
                log.warning("ignored invalid value for %s in %s", setting.name, c.source)
        return out

    def _stack_at(self, decl: _Declared, ref: Scope, entries: Sequence[_Entry | _ConfigEntry],
                  ignored: list[Resolved[Any]]) -> list[Resolved[Any]]:
        """``entries``, the values set at ``ref``, in stack order: by Layer, then rank
        (``Layer``). Config values that don't count go to ``ignored``."""
        setting = decl.setting
        ranked: list[tuple[tuple[int, ...], Resolved[Any]]] = [
            (e.rank, Resolved(e.value, e.provenance, keys=e.keys if e.keys is not None else _keys(e.value, e.provenance),
                              removed=e.removed or None, cleared=e.cleared))
            for e in entries if isinstance(e, _Entry)
        ]
        workspace = STACK_ORDER["workspace"]
        for c, value in self._config_values(setting, entries):
            resolved = _resolved(value, self._config_provenance(c, ref))
            if self._config_applies(decl, ref, value):
                ranked.append(((workspace, c.seq), resolved))
            else:
                ignored.append(resolved)
        ranked.sort(key=lambda x: x[0])
        return [r for _, r in ranked]

    def _config_applies(self, decl: _Declared, ref: Scope, value: Any, *, trusted: bool | None = None) -> bool:
        """Whether a config value at ``ref`` counts. ``trusted`` overrides
        the Workspace's current trust.
        """
        setting = decl.setting
        if setting.code_only or setting.user_only:
            return False
        if not isinstance(ref, DirectoryScope):
            return True
        if setting.read_at == "global":
            return False
        if setting.workspace == "always" or (decl.off_only and value is False):
            return True
        if setting.workspace == "never":
            return False
        return self.core.workspaces.trusted_directory(ref) if trusted is None else trusted

    def config_report(self, at: Scope, raw: Mapping[str, Any]) -> tuple[tuple[str, ...], tuple[str, ...], int]:
        """``ConfigFileLoaded``'s ``pending``, ``ignored`` and ``unknown``
        for a file setting ``raw`` at the DIRECTORY Scope ``at``."""
        pending: list[str] = []
        ignored: list[str] = []
        unknown = 0
        for name, value in raw.items():
            decl = self._declared.get(name)
            if decl is None:
                unknown += 1
                continue
            try:
                value = validate(decl.setting, value)
            except (ValueError, TypeError):
                ignored.append(name)
                continue
            if not self._config_applies(decl, at, value, trusted=True):
                ignored.append(name)
            elif not self._config_applies(decl, at, value):
                pending.append(name)
        return tuple(pending), tuple(ignored), unknown

    # --- writing ---------------------------------------------------------------------

    def values_for(self, owner: Owner, *scopes: Scope) -> SettingValuesImpl:
        return SettingValuesImpl(self, owner, scopes)

    def set_value(self, owner: Owner, setting: Setting[Any], value: Any, at: Scope) -> None:
        setting = self._check_write(owner, setting, "set a Setting", at)
        value = validate(setting, value)
        here = self._here(owner, at)
        mine = self._mine(owner, setting, at)
        cleared = mine.cleared if mine is not None and setting.merge else None
        keys = dict.fromkeys(value, here) if setting.merge else None
        self._put(_Entry(owner, value, here, self.rank(owner), keys, cleared=cleared), setting, at)

    def update_value(self, owner: Owner, setting: Setting[Any], value: Any, at: Scope) -> None:
        """``SettingValues.update``: ``value``'s keys over this owner's own
        value at ``at`` (else an empty Mapping)."""
        setting = self._check_write(owner, setting, "update a Setting", at)
        if not (setting.merge and isinstance(setting.default, Mapping)):
            raise TypeError(f"{setting.name} doesn't merge a table: update needs a merge Setting whose default "
                            "is a Mapping; use set to replace a whole value")
        if not isinstance(value, Mapping):
            raise ValueError(f"{setting.name}: update needs a table")
        mine = self._mine(owner, setting, at)
        base: Mapping[Any, Any] = mine.value if mine is not None else {}
        merged = validate(setting, {**base, **value})
        here = self._here(owner, at)
        old = (mine.keys or {}) if mine is not None else {}
        keys = {k: here if k in value else old.get(k, here) for k in merged}
        removed = {k: p for k, p in mine.removed.items() if k not in value} if mine is not None else {}
        cleared = mine.cleared if mine is not None else None
        self._put(_Entry(owner, merged, here, self.rank(owner), keys, removed, cleared), setting, at)

    def remove_value(self, owner: Owner, setting: Setting[Any], keys: tuple[Any, ...], at: Scope) -> None:
        """``SettingValues.remove``: tombstones for ``keys`` in this owner's value."""
        setting = self._check_merge(owner, setting, "remove from a Setting", at)
        mine = self._mine(owner, setting, at)
        here = self._here(owner, at)
        base = mine.value if mine is not None else _empty(setting)
        gone = set(keys)
        if isinstance(base, Mapping):
            value: Any = MappingProxyType({k: v for k, v in base.items() if k not in gone})
        else:
            value = frozenset(base) - gone
        old = (mine.keys or {}) if mine is not None else {}
        removed = {**(mine.removed if mine is not None else {}), **dict.fromkeys(keys, here)}
        cleared = mine.cleared if mine is not None else None
        self._put(_Entry(owner, value, here, self.rank(owner), {k: old.get(k, here) for k in value}, removed, cleared),
                  setting, at)

    def clear_value(self, owner: Owner, setting: Setting[Any], at: Scope) -> None:
        """``SettingValues.clear``: hide everything below this owner's value."""
        setting = self._check_merge(owner, setting, "clear a Setting", at)
        here = self._here(owner, at)
        self._put(_Entry(owner, _empty(setting), here, self.rank(owner), {}, cleared=here), setting, at)

    def _check_merge(self, owner: Owner, setting: Setting[Any], what: str, at: Scope) -> Setting[Any]:
        setting = self._check_write(owner, setting, what, at)
        if not setting.merge:
            raise TypeError(f"{setting.name} doesn't merge, so it has no keys to hide; use set or unset")
        return setting

    def _mine(self, owner: Owner, setting: Setting[Any], at: Scope) -> _Entry | None:
        return next((e for e in self._at(setting.name, at) if isinstance(e, _Entry) and e.owner is owner), None)

    def _here(self, owner: Owner, at: Scope) -> Provenance:
        """The Provenance of a write by ``owner`` at ``at`` now."""
        file, line = self.core.plugins.config_site(owner)
        return Provenance(owner.name, at, file=file, layer=owner.layer, line=line)

    def rank(self, owner: Owner) -> tuple[int, ...]:
        """``owner``'s place in a Scope's stack, first first: its Layer,
        then its Plugin's rank, then its place among that Plugin's owners."""
        return (STACK_ORDER[owner.layer], *self.core.plugins.rank(owner.plugin), *owner.rank_key)

    def _check_write(self, owner: Owner, setting: Setting[Any], what: str, at: Scope) -> Setting[Any]:
        check_configuration_write(what, lambda session: self._agent_may_write(session, owner, setting, at))
        self._check_own_config(owner, setting)
        decl = self._declaration(setting)
        setting = decl.setting
        for m in at.members:
            if isinstance(m, Activity):
                raise ValueError(f"{setting.name}: Settings aren't set at an Activity's Scope ({m.name})")
            if type(m) not in READS[setting.read_at]:
                declarer = decl.owner.name if decl.owner is not None else "core"
                raise ValueError(f"{setting.name} (declared by {declarer}) has read_at={setting.read_at!r}, "
                                 f"so it is never read at a {m.kind} Scope")
        if decl.extension:
            refuse_view_types(at, f"{setting.name}, an Extension's Setting,")
        if setting.user_only and not _users_config_code(owner):
            raise PermissionError(f"{setting.name} is set only by the user's init.py")
        return setting

    def _agent_may_write(self, session: Owner, owner: Owner, setting: Setting[Any], at: Scope) -> bool:
        """The agent exception (ui/chrome.py): ``session`` may write, as
        itself or a descendant, a Setting of ``AGENT_SETTINGS`` at the Scope
        of a View one of whose sub-owners is ``session`` or a descendant."""
        if not owner.within(session) or not isinstance(at, ViewScope):
            return False
        if all(setting.name != s.name for s in AGENT_SETTINGS):
            return False
        view = self.core.clients.view(at.id)
        return view is not None and any(o.within(session) for o in owners_of(view))

    def _put(self, entry: _Entry, setting: Setting[Any], at: Scope) -> None:
        """Store ``entry`` in place of its owner's previous one."""
        if not self.core.scopes.is_open(at):
            raise ValueError(f"{at} isn't open")
        with self._watch(setting, at):
            self._remove(entry.owner, setting, at)
            table = self._table(setting.name)
            table.add(at, entry)

            def release() -> None:
                if any(e is entry for e in table.at(at)):
                    with self._watch(setting, at):
                        table.remove(at, entry)

            self.core.scopes.own(entry.owner, at, release)

    def unset_value(self, owner: Owner, setting: Setting[Any], at: Scope) -> None:
        setting = self._check_write(owner, setting, "unset a Setting", at)
        if not self.core.scopes.is_open(at):
            raise ValueError(f"{at} isn't open")
        with self._watch(setting, at):
            self._remove(owner, setting, at)

    def _remove(self, owner: Owner, setting: Setting[Any], at: Scope) -> None:
        mine = self._mine(owner, setting, at)
        if mine is not None:
            self._table(setting.name).remove(at, mine)

    def _check_own_config(self, owner: Owner, setting: Setting[Any]) -> None:
        is_own = getattr(self.core.extensions, "is_own_config", None)
        if is_own is not None and is_own(owner, setting):
            raise ValueError(f"an Extension can't set its own Config Setting {setting.name}")

    def set_config(self, source: str, at: Scope, raw: dict[str, Any]) -> None:
        """Replace the values config file ``source`` sets at ``at``."""
        old = [(name, e) for name, table in self._set.items() for e in table.at(at)
               if isinstance(e, _ConfigEntry) and e.source == source]
        touched = {name for name, _ in old} | set(raw)
        watched = [self._declared[n].setting for n in touched if n in self._declared]
        with self._watch_many(watched, at):
            for name, e in old:
                self._table(name).remove(at, e)
            for name, value in raw.items():
                self._table(name).add(at, _ConfigEntry(source, value))

    def config_names(self, at: Scope) -> list[str]:
        return [name for name, table in self._set.items() if any(isinstance(e, _ConfigEntry) for e in table.at(at))]

    def reresolving(self, at: Scope) -> _Watch:
        """Around a change outside the store that affects config values at
        ``at`` (Workspace Trust): publishes ``SettingChanged`` for each
        config-set Setting whose value changed.
        """
        names = self.config_names(at)
        return self._watch_many([self._declared[n].setting for n in names if n in self._declared], at)

    # --- change detection --------------------------------------------------------

    def _watch(self, setting: Setting[Any], at: Scope) -> _Watch:
        return _Watch(self, [setting], at)

    def _watch_many(self, settings: list[Setting[Any]], at: Scope) -> _Watch:
        return _Watch(self, settings, at)

    def _changed(self, setting: Setting[Any], at: Scope) -> None:
        path = self.core.scopes.path_of(at)
        id = self.core.publish(SettingChanged(scope=path, setting=setting, at=at))
        if setting.name in (core_settings.EVENTS_MAX_DEPTH.name, core_settings.EVENTS_MAX_FAILURES.name):
            self.core.bus.max_depth = self.get(core_settings.EVENTS_MAX_DEPTH)
            self.core.bus.max_failures = self.get(core_settings.EVENTS_MAX_FAILURES)
        if id is not None:
            with self.core.bus.handling(id):
                self.core.extensions.setting_changed(setting, at, id)
        if setting.name == core_settings.AGENT_PERMISSIONS.name:
            self.core.agents.tools_changed()  # a denied Agent Tool leaves the tool list
        if setting.name == core_settings.TYPE_FILES.name:
            self.core.buffer_types.rechoose()
        if setting.name == core_settings.FOCUSABLE.name:
            for client in self.core.clients.all():
                client.layout.recheck_focus()


class _Watch:
    """Compare the winners at ``at``'s path before and after a change."""

    def __init__(self, store: SettingsStore, settings: list[Setting[Any]], at: Scope) -> None:
        self.store, self.settings, self.at = store, settings, at
        self.before: list[Any] = []

    def _snapshot(self) -> list[Any]:
        path = self.store.core.scopes.path_of(self.at)
        out: list[tuple[Any, Provenance] | None] = []
        for s in self.settings:
            try:
                r = self.store.resolve_path(s, path)
                out.append((r.value, r.provenance))
            except KeyError:
                out.append(None)
        return out

    def __enter__(self) -> None:
        self.before = self._snapshot()

    def __exit__(self, *exc: object) -> None:
        after = self._snapshot()
        for s, b, a in zip(self.settings, self.before, after):
            if _differs(b, a):
                self.store._changed(s, self.at)


def _users_config_code(owner: Owner) -> bool:
    """The user's config code is running: the ``user`` Plugin itself while
    ``init.py`` (or the starter) loads (``user_only`` Settings)."""
    if not owner.is_user or config_file.get() is None:
        return False
    r = running()
    return r is None or r.is_user


def _keys(value: Any, provenance: Provenance) -> dict[Any, Provenance] | None:
    return dict.fromkeys(value, provenance) if isinstance(value, Mapping) else None


def _empty(setting: Setting[Any]) -> Any:
    """A ``merge`` Setting's value that adds nothing."""
    return MappingProxyType({}) if isinstance(setting.default, Mapping) else frozenset()


def _resolved(value: Any, provenance: Provenance) -> Resolved[Any]:
    return Resolved(value, provenance, keys=_keys(value, provenance))


def _differs(before: Any, after: Any) -> bool:
    if before is None or after is None:
        return before is not after
    if before[0] is after[0]:
        return False
    try:
        return bool(before[0] != after[0])
    except Exception:  # noqa: BLE001 - values with odd equality count as changed
        return True


class SettingValuesImpl:
    """Implements ``SettingValues`` for one owner at each of ``scopes``:
    a write is checked at all of them before it is made at any."""

    def __init__(self, store: SettingsStore, owner: Owner, scopes: tuple[Scope, ...]) -> None:
        self._store, self._owner, self._scopes = store, owner, scopes

    def _checked(self, setting: Setting[Any]) -> tuple[Scope, ...]:
        if len(self._scopes) > 1:
            for scope in self._scopes:
                self._store._check_write(self._owner, setting, "set a Setting", scope)
        return self._scopes

    def set(self, setting: Setting[Any], value: Any) -> None:
        for scope in self._checked(setting):
            self._store.set_value(self._owner, setting, value, scope)

    def update(self, setting: Setting[Any], value: Any) -> None:
        for scope in self._checked(setting):
            self._store.update_value(self._owner, setting, value, scope)

    def remove(self, setting: Setting[Any], *keys: Any) -> None:
        for scope in self._checked(setting):
            self._store.remove_value(self._owner, setting, keys, scope)

    def clear(self, setting: Setting[Any]) -> None:
        for scope in self._checked(setting):
            self._store.clear_value(self._owner, setting, scope)

    def unset(self, setting: Setting[Any]) -> None:
        for scope in self._checked(setting):
            self._store.unset_value(self._owner, setting, scope)
