"""Setting declarations, values, config values, policy and ``SettingChanged``
(WP4, configuration; ADR 0006).

Status: declare, set/unset, resolve with user priority and Workspace
policy (including off-only ``{ext}.enabled``), pending Workspace values
and owner/target cleanup are implemented. Config files are loaded by
``workspaces`` through ``set_config``; user and host config files are not
read yet.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner, check_configuration_write, config_file, running
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import DEFAULT, Provenance, ScopeKind, ScopePath, ScopeRef
from kelpye.interfaces.config.settings import Resolved, Setting
from kelpye.interfaces.runtime.events import SettingChanged

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.settings")

_seq = count()


@dataclass(eq=False, slots=True)
class _Entry:
    owner: Owner
    value: Any
    seq: int = field(default_factory=lambda: next(_seq))
    file: str | None = field(default_factory=config_file.get)
    keys: Mapping[str, Provenance] | None = None  # set by ``update``: where each key was set


@dataclass(eq=False, slots=True)
class _ConfigEntry:
    source: str  # the config file, e.g. "/ws/.kelpye/settings.toml"
    raw: Any
    seq: int = field(default_factory=lambda: next(_seq))


@dataclass(slots=True)
class _Declared:
    setting: Setting[Any]
    owner: Owner | None
    off_only: bool = False  # any Workspace may set it to False, as for ``{ext}.enabled``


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
        self._values: dict[tuple[str, ScopeRef], list[_Entry]] = {}
        self._config: dict[tuple[str, ScopeRef], list[_ConfigEntry]] = {}

    # --- declarations ----------------------------------------------------------

    def declare(self, setting: Setting[Any], owner: Owner | None, *, off_only: bool = False) -> None:
        """``off_only``: an untrusted Workspace may set the Setting only to
        False (``{ext}.enabled``).
        """
        if not isinstance(setting, Setting):
            raise TypeError("declare_setting needs a Setting")
        if setting.name in self._declared:
            raise ValueError(f"Setting {setting.name!r} is already declared")
        decl = _Declared(setting, owner, off_only)
        self._declared[setting.name] = decl

        def release() -> None:
            if self._declared.get(setting.name) is decl:
                del self._declared[setting.name]

        if owner is not None:
            self.core.scopes.own(owner, ScopeRef(ScopeKind.USER), release)

    def declared(self) -> list[Setting[Any]]:
        return [d.setting for d in self._declared.values()]

    def find(self, name: str) -> Setting[Any] | None:
        d = self._declared.get(name)
        return d.setting if d is not None else None

    def _declaration(self, setting: Setting[Any]) -> _Declared:
        d = self._declared.get(setting.name)
        if d is None:
            raise KeyError(setting.name)
        return d

    # --- reading -------------------------------------------------------------------

    def get[T](self, setting: Setting[T], at: ScopePath) -> T:
        return self.resolve(setting, at).value

    def resolve[T](self, setting: Setting[T], at: ScopePath) -> Resolved[T]:
        decl = self._declaration(setting)
        found: list[Resolved[T]] = []
        ignored: list[Resolved[T]] = []
        for ref in at:
            if ref.kind is ScopeKind.DEFAULT:
                continue
            found.extend(self._candidates(decl, ref, ignored))
        if found:
            winner, *rest = found
            return Resolved(winner.value, winner.provenance, tuple(rest), tuple(ignored), winner.keys)
        default = decl.setting.default
        provenance = self._default_provenance(decl)
        return Resolved(default, provenance, (), tuple(ignored), _keys(default, provenance))

    @staticmethod
    def _default_provenance(decl: _Declared) -> Provenance:
        return Provenance(decl.owner.name if decl.owner is not None else "core", DEFAULT)

    def setter(self, setting: Setting[Any], at: ScopePath) -> Owner | None:
        """The owner whose code value of ``setting`` is in effect along ``at``,
        or None when the value comes from config or the default. Code-only
        Setting callables (mode line, view title) run as this owner.
        """
        resolved = self.resolve(setting, at)
        for e in self._values.get((setting.name, resolved.provenance.scope), []):
            if e.value is resolved.value and e.owner.name == resolved.provenance.source:
                return e.owner
        return None

    def _config_values(self, setting: Setting[Any], ref: ScopeRef) -> list[tuple[_ConfigEntry, Any]]:
        """The config values set at ``ref`` that pass validation."""
        out = []
        for c in self._config.get((setting.name, ref), []):
            try:
                out.append((c, validate(setting, c.raw)))
            except (ValueError, TypeError):
                log.warning("ignored invalid value for %s in %s", setting.name, c.source)
        return out

    def _candidates(self, decl: _Declared, ref: ScopeRef, ignored: list[Resolved[Any]]) -> list[Resolved[Any]]:
        setting = decl.setting
        entries = self._values.get((setting.name, ref), [])
        users = [e for e in entries if e.owner.is_user]
        others = sorted((e for e in entries if not e.owner.is_user), key=lambda e: e.seq, reverse=True)
        out = [_resolved(e.value, Provenance(e.owner.name, ref, file=e.file), e.keys) for e in users]
        configs: list[Resolved[Any]] = []
        for c, value in self._config_values(setting, ref):
            resolved = _resolved(value, Provenance(c.source, ref), None)
            (configs if self._config_applies(decl, ref, value) else ignored).append(resolved)
        out.extend(configs)
        out.extend(_resolved(e.value, Provenance(e.owner.name, ref), e.keys) for e in others)
        return out

    def _config_applies(self, decl: _Declared, ref: ScopeRef, value: Any, *, trusted: bool | None = None) -> bool:
        """Whether a config value at ``ref`` counts. ``trusted`` overrides
        the Workspace's current trust.
        """
        setting = decl.setting
        if setting.code_only or setting.user_only:
            return False
        if ref.kind not in (ScopeKind.WORKSPACE, ScopeKind.HOST):
            return True
        if setting.workspace == "always" or (decl.off_only and value is False):
            return True
        if setting.workspace == "never":
            return False
        return self.core.workspaces.trusted_ref(ref) if trusted is None else trusted

    def pending(self, at: ScopeRef) -> tuple[str, ...]:
        """The Settings config sets at ``at`` that only trusting it would activate."""
        out = []
        for name in self.config_names(at):
            decl = self._declared.get(name)
            if decl is not None and any(
                not self._config_applies(decl, at, v) and self._config_applies(decl, at, v, trusted=True)
                for _, v in self._config_values(decl.setting, at)
            ):
                out.append(name)
        return tuple(out)

    # --- writing ---------------------------------------------------------------------

    def values_for(self, owner: Owner, scope: ScopeRef) -> SettingValuesImpl:
        return SettingValuesImpl(self, owner, scope)

    def set_value(self, owner: Owner, setting: Setting[Any], value: Any, at: ScopeRef) -> None:
        setting = self._check_write(owner, setting, "set a Setting")
        self._put(owner, setting, validate(setting, value), at, None)

    def update_value(self, owner: Owner, setting: Setting[Any], value: Any, at: ScopeRef) -> None:
        """``SettingValues.update``: merge ``value``'s keys into this owner's
        value at ``at``, else the default, and record where each key was set."""
        setting = self._check_write(owner, setting, "update a Setting")
        decl = self._declaration(setting)
        if not isinstance(setting.default, Mapping):
            raise TypeError(f"{setting.name} isn't a table: update needs a Setting whose default is a Mapping")
        if not isinstance(value, Mapping):
            raise ValueError(f"{setting.name}: update needs a table")
        mine = next((e for e in self._values.get((setting.name, at), []) if e.owner is owner), None)
        if mine is not None and isinstance(mine.value, Mapping):
            base: Mapping[Any, Any] = mine.value
            keys = dict(mine.keys) if mine.keys is not None else dict.fromkeys(
                base, Provenance(owner.name, at, file=mine.file))
        else:
            base = setting.default
            keys = dict.fromkeys(base, self._default_provenance(decl))
        merged = validate(setting, {**base, **value})
        here = Provenance(owner.name, at, file=config_file.get() if owner.plugin == "user" else None)
        keys.update(dict.fromkeys(value, here))
        self._put(owner, setting, merged, at, {k: keys[k] for k in merged if k in keys})

    def _check_write(self, owner: Owner, setting: Setting[Any], what: str) -> Setting[Any]:
        check_configuration_write(what)
        self._check_own_config(owner, setting)
        setting = self._declaration(setting).setting
        if setting.user_only and not _users_config_code(owner):
            raise PermissionError(f"{setting.name} is set only by the user's system-init.py and init.py")
        return setting

    def _put(self, owner: Owner, setting: Setting[Any], value: Any, at: ScopeRef,
               keys: Mapping[str, Provenance] | None) -> None:
        if not self.core.scopes.is_open(at):
            raise ValueError(f"{at} isn't open")
        with self._watch(setting, at):
            self._remove(owner, setting.name, at)
            entry = _Entry(owner, value, keys=keys)
            entries = self._values.setdefault((setting.name, at), [])
            entries.append(entry)

            def release() -> None:
                if entry in entries:
                    with self._watch(setting, at):
                        entries.remove(entry)

            self.core.scopes.own(owner, at, release)

    def unset_value(self, owner: Owner, setting: Setting[Any], at: ScopeRef) -> None:
        setting = self._check_write(owner, setting, "unset a Setting")
        if not self.core.scopes.is_open(at):
            raise ValueError(f"{at} isn't open")
        with self._watch(setting, at):
            self._remove(owner, setting.name, at)

    def _remove(self, owner: Owner, name: str, at: ScopeRef) -> None:
        entries = self._values.get((name, at))
        if entries:
            entries[:] = [e for e in entries if e.owner is not owner]

    def _check_own_config(self, owner: Owner, setting: Setting[Any]) -> None:
        is_own = getattr(self.core.extensions, "is_own_config", None)
        if is_own is not None and is_own(owner, setting):
            raise ValueError(f"an Extension can't set its own Config Setting {setting.name}")

    def set_config(self, source: str, at: ScopeRef, raw: dict[str, Any]) -> None:
        """Replace the values config file ``source`` sets at ``at``."""
        touched = {name for (name, ref), es in self._config.items() if ref == at for e in es if e.source == source}
        touched |= set(raw)
        watched = [self._declared[n].setting for n in touched if n in self._declared]
        with self._watch_many(watched, at):
            for key in list(self._config):
                if key[1] == at:
                    self._config[key] = [e for e in self._config[key] if e.source != source]
            for name, value in raw.items():
                self._config.setdefault((name, at), []).append(_ConfigEntry(source, value))

    def config_names(self, at: ScopeRef) -> list[str]:
        return [name for (name, ref), es in self._config.items() if ref == at and es]

    def reresolving(self, at: ScopeRef) -> _Watch:
        """Around a change outside the store that affects config values at
        ``at`` (Workspace trust): publishes ``SettingChanged`` for each
        config-set Setting whose value changed.
        """
        names = self.config_names(at)
        return self._watch_many([self._declared[n].setting for n in names if n in self._declared], at)

    # --- change detection --------------------------------------------------------

    def _watch(self, setting: Setting[Any], at: ScopeRef) -> _Watch:
        return _Watch(self, [setting], at)

    def _watch_many(self, settings: list[Setting[Any]], at: ScopeRef) -> _Watch:
        return _Watch(self, settings, at)

    def _changed(self, setting: Setting[Any], at: ScopeRef) -> None:
        path = self.core.scopes.path_of(at)
        id = self.core.publish(SettingChanged(scope=path, setting=setting, at=at))
        if setting.name in (core_settings.EVENTS_MAX_DEPTH.name, core_settings.EVENTS_MAX_FAILURES.name):
            from kelpye.interfaces.config.scope import USER

            glob = (USER, DEFAULT)
            self.core.bus.max_depth = self.get(core_settings.EVENTS_MAX_DEPTH, glob)
            self.core.bus.max_failures = self.get(core_settings.EVENTS_MAX_FAILURES, glob)
        if id is not None:
            with self.core.bus.handling(id):
                self.core.extensions.setting_changed(setting, at, id)
        if setting.name == core_settings.AGENT_SCOPES.name:
            self.core.agents.tools_changed()  # a denied Agent Tool leaves the tool list
        if setting.name == core_settings.TYPE_FILES.name:
            self.core.buffer_types.rechoose()


class _Watch:
    """Compare the winners at ``at``'s path before and after a change."""

    def __init__(self, store: SettingsStore, settings: list[Setting[Any]], at: ScopeRef) -> None:
        self.store, self.settings, self.at = store, settings, at
        self.before: list[Any] = []

    def _snapshot(self) -> list[Any]:
        path = self.store.core.scopes.path_of(self.at)
        out: list[tuple[Any, Provenance] | None] = []
        for s in self.settings:
            try:
                r = self.store.resolve(s, path)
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
    ``system-init.py`` or ``init.py`` loads (``user_only`` Settings)."""
    if not owner.is_user or config_file.get() is None:
        return False
    r = running()
    return r is None or r.is_user


def _keys(value: Any, provenance: Provenance) -> Mapping[str, Provenance] | None:
    return dict.fromkeys(value, provenance) if isinstance(value, Mapping) else None


def _resolved(value: Any, provenance: Provenance, keys: Mapping[str, Provenance] | None) -> Resolved[Any]:
    return Resolved(value, provenance, keys=keys if keys is not None else _keys(value, provenance))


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
    """Implements ``SettingValues`` for one owner at one Scope."""

    def __init__(self, store: SettingsStore, owner: Owner, scope: ScopeRef) -> None:
        self._store, self._owner, self._scope = store, owner, scope

    def _at(self, at: ScopeRef | None) -> ScopeRef:
        if at is None:
            return self._scope
        if isinstance(at, ScopeRef) and at.kind is ScopeKind.TYPE:
            raise ValueError("set values for a Buffer Type through Registrar.at(T), not at=")
        return at

    def set(self, setting: Setting[Any], value: Any, *, at: ScopeRef | None = None) -> None:
        self._store.set_value(self._owner, setting, value, self._at(at))

    def update(self, setting: Setting[Any], value: Any, *, at: ScopeRef | None = None) -> None:
        self._store.update_value(self._owner, setting, value, self._at(at))

    def unset(self, setting: Setting[Any], *, at: ScopeRef | None = None) -> None:
        self._store.unset_value(self._owner, setting, self._at(at))
