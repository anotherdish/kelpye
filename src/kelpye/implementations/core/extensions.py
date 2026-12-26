"""Extension classes, Activation Rules, instances, reconcile and rebuild.

Status: register (Config Settings with doc and validation, and
``{name}.enabled``, read at the class's ``read_at``), rules, synchronous
reconcile with attach/detach Events, explicit attach (``Registrar.attach``),
``attached``, and rebuild on ``SettingChanged`` or when a target's Scope
path changes (``refresh``) are implemented. ``{name}.enabled`` is declared
off-only: a directory file whose Workspace is untrusted can only set it to
False.

An explicitly attached instance has an ``_Attachment`` and no rule:
reconcile leaves it alone unless ``{name}.enabled`` turns False, and a
rebuild re-attaches it under the same ``_Attachment``.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import logging
import re
import types
import typing
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner, run_as
from kelpye.implementations.core.registrar import RegistrarImpl
from kelpye.implementations.core.scopes import holds
from kelpye.implementations.core.settings import READS
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, BufferScope, Provenance, Scope, ScopePath, ViewScope
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime import agent as runtime_agent
from kelpye.interfaces.runtime.agent_permissions import ATTACH, MAX_CONSEQUENCE
from kelpye.interfaces.runtime.events import EventId, ExtensionAttached, ExtensionDetached
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, ScopeTarget
from kelpye.interfaces.runtime.harness import HARNESS_SYNC
from kelpye.interfaces.ui.keymap import check_text

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.extensions")

_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


@dataclass(eq=False, slots=True)
class _Class:
    cls: type[Extension]
    owner: Owner
    settings: dict[str, Setting[Any]]  # field name -> Setting
    enabled: Setting[bool]


@dataclass(eq=False, slots=True)
class _Rule:
    rule: ActivationRule
    owner: Owner
    seq: int


@dataclass(eq=False, slots=True)
class _Instance:
    cls: _Class
    target: Any
    ref: Scope
    owner: Owner
    config: Any
    rule: str
    settings: frozenset[str] = field(default_factory=frozenset)
    attached: bool = False
    extension: Extension | None = None
    attachment: _Attachment | None = None  # explicitly attached (``Registrar.attach``)
    rebuilding: bool = False


class _Attachment:
    """Implements ``Attachment``: a handle on an explicitly attached instance
    that outlives rebuilds."""

    def __init__(self, manager: ExtensionManager, key: tuple[str, Scope]) -> None:
        self._manager = manager
        self._key = key
        self.closed = False
        self.untrack: Callable[[], None] = lambda: None  # forget the attacher's cleanup

    @property
    def extension(self) -> Any:
        inst = self._manager._instances.get(self._key)
        if self.closed or inst is None or inst.attachment is not self:
            return None
        return inst.extension

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.untrack()
        inst = self._manager._instances.get(self._key)
        if inst is not None and inst.attachment is self:
            self._manager._detach(self._key)


def target_ref(target: ScopeTarget) -> Scope:
    """The VIEW or BUFFER Scope of a View or Buffer."""
    scope = getattr(target, "scope", None)
    if not isinstance(scope, (ViewScope, BufferScope)):
        raise TypeError(f"Extensions attach to a View or Buffer, not {type(target).__name__}")
    return scope


class ExtensionManager:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._classes: dict[str, _Class] = {}
        self._rules: list[_Rule] = []
        self._rule_seq = 0
        self._instances: dict[tuple[str, Scope], _Instance] = {}
        self._targets: dict[Scope, Any] = {}

    # --- registration -----------------------------------------------------------

    def register(self, cls: type[Extension], owner: Owner) -> None:
        name = getattr(cls, "name", None)
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ValueError(f"invalid Extension name: {name!r}")
        if name in self._classes:
            raise ValueError(f"Extension {name!r} is already registered")
        tool = isinstance(cls, type) and issubclass(cls, runtime_agent.AgentTool)
        if tool:
            runtime_agent.tool_spec(cls)  # raises ValueError for a tool the core can't advertise
            if cls.consequence:
                check_text(cls.consequence, MAX_CONSEQUENCE)
            if name in (ATTACH.name, HARNESS_SYNC) or self.core.commands.get(name) is not None:
                raise ValueError(f"{name!r} is a Command's name or the core's own")
        config = getattr(cls, "Config", None)
        if config is None or not dataclasses.is_dataclass(config):
            raise ValueError(f"{name}.Config must be a dataclass")
        read_at = getattr(cls, "read_at", None)
        if read_at not in READS:
            raise ValueError(f"{name}.read_at must be one of {tuple(READS)}, not {read_at!r}")
        hints = typing.get_type_hints(config)
        settings: dict[str, Setting[Any]] = {}
        for f in dataclasses.fields(config):
            if f.default is not dataclasses.MISSING:
                default = f.default
            elif f.default_factory is not dataclasses.MISSING:
                default = f.default_factory()
            else:
                raise ValueError(f"{name}.Config.{f.name} needs a default")
            hint = hints.get(f.name, object)
            typ = typing.get_origin(hint) or hint
            if not isinstance(typ, type):
                typ = object
            check = f.metadata.get("validate") or (_checker(hint) if typing.get_origin(hint) is not None else None)
            if check is not None:
                try:
                    default = check(default)
                except (TypeError, ValueError) as e:
                    raise ValueError(f"{name}.Config.{f.name} has an invalid default: {e}") from None
            settings[f.name] = Setting(f"{name}.{f.name}", typ, default, f.metadata.get("doc", ""),
                                       read_at=read_at, workspace=f.metadata.get("workspace"), validate=check)
        enabled: Setting[bool] = Setting(f"{name}.enabled", bool, True, f"Whether {name} attaches.",
                                         read_at=read_at)
        for s in settings.values():
            self.core.settings.declare(s, owner, extension=True)
        self.core.settings.declare(enabled, owner, off_only=True, extension=True)
        entry = _Class(cls, owner, settings, enabled)
        self._classes[name] = entry

        def release() -> None:
            for key, inst in list(self._instances.items()):
                if inst.cls is entry:
                    self._detach(key)
            self._classes.pop(name, None)
            if tool:
                self.core.agents.tools_changed()

        self.core.scopes.own(owner, GLOBAL, release)
        if tool:
            self.core.agents.tools_changed()
            return  # Agent Tools are called, never attached
        for target in list(self._targets.values()):
            self.reconcile(target)

    def add_rule(self, rule: ActivationRule, owner: Owner) -> None:
        _refuse_tool(rule.extension)
        self._rule_seq += 1
        entry = _Rule(rule, owner, self._rule_seq)
        self._rules.append(entry)

        def release() -> None:
            self._rules.remove(entry)
            for target in list(self._targets.values()):
                self.reconcile(target)

        self.core.scopes.own(owner, GLOBAL, release)
        for target in list(self._targets.values()):
            self.reconcile(target)

    def types(self, base: type) -> list[type[Extension]]:
        """``PluginApi.extension_types``."""
        if not isinstance(base, type):
            raise TypeError(f"extension_types needs a class, not {base!r}")
        return [c.cls for c in self._classes.values() if issubclass(c.cls, base)]

    def agent_tools(self) -> list[tuple[type[runtime_agent.AgentTool], Owner, object]]:
        """The enabled Agent Tools, in registration order, with their Plugins
        and registrations (``tool_provider``)."""
        return [(c.cls, c.owner, c) for c in self._classes.values()
                if issubclass(c.cls, runtime_agent.AgentTool) and self.core.settings.get(c.enabled)]

    def tool_permissions(self) -> list[tuple[type[runtime_agent.AgentTool], Provenance]]:
        """Every registered Agent Tool, enabled or not, with who provides it."""
        return [(c.cls, Provenance(c.owner.name, GLOBAL)) for c in self._classes.values()
                if issubclass(c.cls, runtime_agent.AgentTool)]

    def tools_owned_by(self, plugin: str) -> set[str]:
        """Names of the Agent Tools ``plugin`` registers."""
        return {c.cls.name for c in self._classes.values()
                if c.owner.plugin == plugin and issubclass(c.cls, runtime_agent.AgentTool)}

    def tool_provider(self, name: str) -> object | None:
        """The registration of the Agent Tool ``name``, which Agent Permission grants hold."""
        c = self._classes.get(name)
        return c if c is not None and issubclass(c.cls, runtime_agent.AgentTool) else None

    def tool_config(self, cls: type[Extension]) -> Any:
        """A new Config for ``cls`` read globally (an Agent Tool's ``read_at``)."""
        entry = self._entry(cls)
        if entry is None:
            raise KeyError(cls.name)
        return self._config(entry, GLOBAL_PATH)

    def _entry(self, cls: type[Extension]) -> _Class | None:
        entry = self._classes.get(getattr(cls, "name", None))  # type: ignore[arg-type]
        return entry if entry is not None and entry.cls is cls else None

    def config_settings(self, cls: type[Extension], fields: Sequence[str]) -> list[Setting[Any]]:
        """``UserApi.configure``: the Settings of ``cls``'s Config ``fields``
        (``enabled`` included). ValueError if ``cls`` isn't registered,
        KeyError for an unknown field."""
        entry = self._entry(cls)
        if entry is None:
            raise ValueError(f"{getattr(cls, 'name', cls)!r} isn't a registered Extension; enable its Plugin first")
        out = []
        for f in fields:
            s = entry.enabled if f == "enabled" else entry.settings.get(f)
            if s is None:
                raise KeyError(f"{entry.cls.name}.{f}")
            out.append(s)
        return out

    def attach(self, cls: type[Extension], target: ScopeTarget, by: Owner) -> _Attachment:
        """``Registrar.attach``."""
        _refuse_tool(cls)
        entry = self._entry(cls)
        if entry is None:
            raise KeyError(f"{getattr(cls, 'name', cls)!r} isn't a registered Extension")
        ref = target_ref(target)
        if not self.core.scopes.is_open(ref):
            raise ValueError(f"{ref} isn't open")
        self.reconcile(target)  # tracks the target, so it detaches when the target closes
        key = (entry.cls.name, ref)
        if key in self._instances:
            raise ValueError(f"{entry.cls.name} is already attached to {ref}")
        if not self.core.settings.get_path(entry.enabled, self.core.scopes.path_of(ref)):
            raise ValueError(f"{entry.cls.name} is disabled at {ref}")
        attachment = _Attachment(self, key)
        self._attach(entry, target, ref, f"attached by {by.name}", attachment)
        if not attachment.closed:
            attachment.untrack = by.track(attachment.close)  # closes it at once if ``by`` already has
        return attachment

    def is_own_config(self, owner: Owner, setting: Setting[Any]) -> bool:
        for inst in self._instances.values():
            if inst.owner is owner and setting.name in inst.settings:
                return True
        return False

    # --- reconcile --------------------------------------------------------------

    def reconcile(self, target: ScopeTarget) -> None:
        ref = target_ref(target)
        if not self.core.scopes.is_open(ref):
            self._targets.pop(ref, None)
            return
        if ref not in self._targets:
            self._targets[ref] = target
            self.core.scopes.own(None, ref, lambda: self._forget(ref))
        for name, entry in list(self._classes.items()):
            key = (name, ref)
            explicit = key in self._instances and self._instances[key].attachment is not None
            rule = None if explicit else self._matching_rule(entry, target, ref)
            present = key in self._instances
            path = self.core.scopes.path_of(ref)
            enabled = self.core.settings.get_path(entry.enabled, path)
            if present and self._instances[key].attachment is not None:
                if not enabled:
                    self._detach(key)  # explicit: only ``enabled`` detaches it here
                continue
            want = rule is not None and enabled
            if want and not present:
                assert rule is not None
                self._attach(entry, target, ref, rule.rule.name)
            elif not want and present:
                self._detach(key)

    def _matching_rule(self, entry: _Class, target: Any, ref: Scope) -> _Rule | None:
        for r in self._rules:
            if r.rule.extension is not entry.cls or r.rule.scope is not type(ref):
                continue
            try:
                with run_as(r.owner):
                    if r.rule.when(target):
                        return r
            except Exception:  # noqa: BLE001 - a failing rule counts as False
                log.warning("rule %s of %s failed", r.rule.name, r.owner.name, exc_info=True)
        return None

    def _config(self, entry: _Class, path: ScopePath) -> Any:
        values = {f: self.core.settings.get_path(s, path) for f, s in entry.settings.items()}
        return entry.cls.Config(**values)

    def _attach(self, entry: _Class, target: Any, ref: Scope, rule: str,
                attachment: _Attachment | None = None) -> None:
        name = entry.cls.name
        owner = entry.owner.instance(f"{entry.owner.plugin}/{name}")
        config = self._config(entry, self.core.scopes.path_of(ref))
        inst = _Instance(entry, target, ref, owner, config, rule,
                         frozenset(s.name for s in entry.settings.values()), attachment=attachment)
        self._instances[(name, ref)] = inst
        owner.track(lambda: self._gone((name, ref), inst))
        self.core.scopes.own(owner, ref, owner.close)
        try:
            with run_as(owner), self.core.tracer.span("extension.attach", owner=owner.name):
                instance = entry.cls(config)
                instance.attach(RegistrarImpl(self.core, owner, ref), target)
        except Exception:  # noqa: BLE001 - logged against the Plugin (Extension.attach)
            log.warning("Extension %s failed to attach", name, exc_info=True)
            owner.close()
            return
        inst.attached = True
        inst.extension = instance
        self.core.publish(ExtensionAttached(scope=self.core.scopes.path_of(ref), extension=name, at=ref))

    def _detach(self, key: tuple[str, Scope]) -> None:
        inst = self._instances.get(key)
        if inst is not None:
            inst.owner.close()

    def _gone(self, key: tuple[str, Scope], inst: _Instance) -> None:
        """The instance's owner closed: detached, target closed or Plugin unloaded."""
        if self._instances.get(key) is inst:
            del self._instances[key]
        if inst.attachment is not None and not inst.rebuilding:
            inst.attachment.close()
        if inst.attached:
            inst.attached = False
            self.core.publish(ExtensionDetached(scope=self.core.scopes.path_of(inst.ref), extension=key[0], at=inst.ref))

    def _forget(self, ref: Scope) -> None:
        self._targets.pop(ref, None)
        for key in [k for k in self._instances if k[1] == ref]:
            self._detach(key)

    # --- questions and rebuilds -----------------------------------------------------

    def attached(self, at: ScopeTarget) -> list[tuple[str, Scope, Provenance]]:
        """``PluginApi.extensions``: on ``at`` and, for a View, on its Buffer."""
        ref = target_ref(at)
        refs = {ref}
        if isinstance(ref, ViewScope):
            refs.add(target_ref(at.buffer))  # type: ignore[union-attr]
        return [(name, ref, Provenance(inst.cls.owner.name, ref, inst.rule))
                for (name, ref), inst in self._instances.items() if ref in refs]

    def setting_changed(self, setting: Setting[Any], at: Scope, cause: EventId) -> None:
        """Rebuild instances under ``at`` whose Config changed. The caller
        runs this inside ``bus.handling(cause)``.
        """
        if any(setting.name == c.enabled.name for c in self._classes.values()):
            self.core.agents.tools_changed()
            for ref, target in list(self._targets.items()):
                if holds(at, self.core.scopes.path_of(ref)):
                    self.reconcile(target)
            return
        for key, inst in list(self._instances.items()):
            if setting.name in inst.settings and holds(at, self.core.scopes.path_of(inst.ref)):
                self._rebuild_if_changed(key, inst)

    def refresh(self, target: ScopeTarget) -> None:
        """``target``'s Scope path changed (``Buffers.set_directory``):
        reconcile it, then rebuild its instances whose Config changed."""
        self.reconcile(target)
        ref = target_ref(target)
        for key, inst in list(self._instances.items()):
            if key[1] == ref:
                self._rebuild_if_changed(key, inst)

    def _rebuild_if_changed(self, key: tuple[str, Scope], inst: _Instance) -> None:
        if self._instances.get(key) is not inst:
            return
        config = self._config(inst.cls, self.core.scopes.path_of(inst.ref))
        if config == inst.config:
            return
        if inst.attachment is not None:
            inst.rebuilding = True
            self._detach(key)
            if not inst.attachment.closed:
                self._attach(inst.cls, inst.target, inst.ref, inst.rule, inst.attachment)
            return
        self._detach(key)
        self.reconcile(inst.target)


def _refuse_tool(cls: Any) -> None:
    if isinstance(cls, type) and issubclass(cls, runtime_agent.AgentTool):
        raise TypeError(f"{cls.name} is an Agent Tool: tools are called by Agent Sessions, not attached to Scopes")


def _checker(hint: Any) -> Callable[[Any], Any]:
    """A ``validate`` for a Config field from its type hint (see ``Extension``):
    checks containers element by element and freezes them."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if hint is Any or hint is object:
        return lambda v: v
    if origin is None:
        if hint is float:
            def to_float(v: Any) -> float:
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise ValueError(f"expected a number, not {type(v).__name__}")
                return float(v)
            return to_float
        if isinstance(hint, type):
            def is_instance(v: Any) -> Any:
                if not isinstance(v, hint):
                    raise ValueError(f"expected {hint.__name__}, not {type(v).__name__}")
                return v
            return is_instance
        return lambda v: v  # a forward reference or type variable: not checked
    if origin is typing.Literal:
        def one_of(v: Any) -> Any:
            if v not in args:
                raise ValueError(f"must be one of {args}")
            return v
        return one_of
    if origin in (typing.Union, types.UnionType):
        options = [_checker(a) for a in args]

        def any_of(v: Any) -> Any:
            for check in options:
                try:
                    return check(v)
                except (TypeError, ValueError):
                    continue
            raise ValueError(f"expected {hint}")
        return any_of
    if origin in (tuple, list, collections.abc.Sequence):
        variadic = origin is not tuple or (len(args) == 2 and args[1] is Ellipsis)
        items = [_checker(args[0] if args else Any)] if variadic else [_checker(a) for a in args]

        def sequence(v: Any) -> Any:
            if isinstance(v, (str, bytes)) or not isinstance(v, (list, tuple)):
                raise ValueError(f"expected a list, not {type(v).__name__}")
            if not variadic and len(v) != len(items):
                raise ValueError(f"expected {len(items)} items, not {len(v)}")
            out = [items[0](x) for x in v] if variadic else [c(x) for c, x in zip(items, v)]
            return list(out) if origin is list else tuple(out)
        return sequence
    if origin in (dict, collections.abc.Mapping):
        key = _checker(args[0] if args else Any)
        value = _checker(args[1] if len(args) > 1 else Any)

        def mapping(v: Any) -> Any:
            if not isinstance(v, collections.abc.Mapping):
                raise ValueError(f"expected a table, not {type(v).__name__}")
            out = {key(k): value(x) for k, x in v.items()}
            return out if origin is dict else types.MappingProxyType(out)
        return mapping
    if origin in (frozenset, set, collections.abc.Set):
        item = _checker(args[0] if args else Any)

        def items_set(v: Any) -> Any:
            if isinstance(v, (str, bytes)) or not isinstance(v, (list, tuple, set, frozenset)):
                raise ValueError(f"expected a list, not {type(v).__name__}")
            out = {item(x) for x in v}
            return out if origin is set else frozenset(out)
        return items_set
    return _checker(origin) if isinstance(origin, type) else (lambda v: v)
