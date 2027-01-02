"""Installed and enabled Plugins, the ``user`` Plugin, the starter
configuration, loading and reloading the configuration, the ``*init*``
Init Report and ``UserApi.patch``.

Installed isn't enabled: ``kelpye.plugins`` entry points are listed by name
without importing them, for plugins-show. A Plugin runs only when
configuration imports its class and passes it to ``UserApi.enable``.

Startup and ``config-reload`` load the configuration the same way, in two
steps: ``_load`` runs ``init.py``'s module body (its imports happen here),
then ``_activate`` runs its ``activate`` as the ``user`` Plugin. A Reload
first takes the configuration's modules out of ``sys.modules``
(``reload.ModuleSnapshot``), and tears the running configuration down only
once the new code has loaded. If activating it fails, the old modules go back and the previous
load's ``activate`` runs again; if that fails too, the starter
configuration (``kelpye_core_plugins/starter.py``). The starter is also what
runs when there is no ``init.py``, or with ``--no-init``;
``starter-config-save`` writes an ``init.py`` that runs it and then the user's own lines.
"""

from __future__ import annotations

import asyncio
import functools
import importlib
import importlib.metadata
import inspect
import itertools
import logging
import os
import sys
import traceback
from collections.abc import Awaitable, Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from kelpye.implementations.core.agent_permissions import check_rules
from kelpye.implementations.core.owners import Owner, check_configuration_write, config_file, run_as, running
from kelpye.implementations.core.registrar import PluginApiImpl, RegistrarImpl, UserApiImpl
from kelpye.implementations.core.reload import (
    InitReport,
    ModuleSnapshot,
    Outcome,
    PurgeRule,
    changed_files,
    libraries,
    matching_files,
    sha256_files,
    survivors,
    weak_refs,
)
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, Scope
from kelpye.interfaces.core_defaults import CORE_KEYS
from kelpye.interfaces.runtime.agent_permissions import Glob
from kelpye.interfaces.runtime.events import EventId, EventRecord, KeyInput, LoadEnded
from kelpye.interfaces.runtime.plugin import KeyConflict, KeyDefault, KeyOffer, Patch, Plugin, UserApi
from kelpye.interfaces.ui.keymap import C_G, KeyBind, KeyBindGroup, KeySequence, format_keys
from kelpye.interfaces.ui.notification import Level

type _Target = tuple[Scope, KeyBindGroup | None]
from kelpye.interfaces.commands import init_report_close, starter_config_save
from kelpye.interfaces.ui.view import AtCenter

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.plugins")

type Init = Callable[[UserApi], None | Awaitable[None]]

ENTRY_POINT_GROUP = "kelpye.plugins"
RESERVED = frozenset({"user", "core"})
"""Owner names no Plugin may take: the user's config and the core's own Commands."""
INIT_REPORT = "*init*"
NO_CONFIG_DIR = "kelpye is running without a config directory (--no-init)"
_SRC = Path(__file__).resolve().parents[3]
STARTER = _SRC / "kelpye_core_plugins" / "starter.py"
"""The starter configuration: what runs without an ``init.py``, and the fallback.
Run from source by path, so the core imports no Plugin."""
INIT_TEMPLATE = STARTER.with_name("init_template.py")
"""The ``init.py`` that ``starter-config-save`` writes: it runs the starter, then the user's own lines."""
_PACKAGES = (f"{_SRC / 'kelpye'}{os.sep}", f"{_SRC / 'kelpye_core_plugins'}{os.sep}")
"""kelpye's own code: never the user's config code (``PluginManager.config_site``)."""

@dataclass(eq=False, frozen=True, slots=True)
class _Load:
    """One load's ``activate``, and why it is the starter's (None if it is
    ``init.py``'s). The running load is kept to activate again if a Reload fails."""

    activate: Init
    starter: str | None = None


class PluginManager:
    def __init__(self, core: Core) -> None:
        self.core = core
        self.user = Owner("user", layer="user")
        self.user_api = UserApiImpl(core, self.user, GLOBAL)
        self.report: InitReport | None = None
        self.report_buffer: BufferImpl | None = None
        """``*init*``, rewritten in place by each load; looked up by reference, never by name."""
        self.starter: str | None = None
        """Why the starter configuration runs in place of ``init.py``; None if it doesn't."""
        self._starter_wrote = False  # the shipped starter made a write in the running load
        self._disabled_offers: set[str] = set()  # Permissions offered by Plugins the running load disabled
        self._core_keys_for: Owner | None = None  # whose Keymaps hold the core's offers (``bind_keys``)
        self.idle = asyncio.Event()
        """Set except while a Reload runs; Clients' input waits for it."""
        self.idle.set()
        self._entry_points: dict[str, importlib.metadata.EntryPoint] = {}
        self._enabled: dict[str, tuple[type[Plugin], Owner]] = {}  # activation order
        self._enable_seq: dict[str, int] = {}  # each Plugin's latest activation, for ``rank``
        self._seq = itertools.count(1)
        self._activating: set[str] = set()
        self._savers: dict[str, Callable[[], bytes]] = {}  # of the enabled Plugins (``keep``)
        self._kept: dict[str, bytes] = {}  # what a Reload's unloaded Plugins saved, until they load again
        self._patches: list[Patch] = []
        self._init: Init | None = None
        self._config_dir: Path | None = None
        self._good: _Load | None = None  # the running load, unless it fell back to the starter
        self._hashes: dict[Path, str] = {}  # the configuration's files as the running load read them
        self._reloading = False
        self._show_on_attach = False

    # --- installed and enabled ---------------------------------------------------

    def discover_entry_points(self) -> None:
        """Note every ``kelpye.plugins`` entry point by name, importing nothing."""
        found: dict[str, importlib.metadata.EntryPoint] = {}
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            found.setdefault(ep.name, ep)
        self._entry_points = found

    def installed(self) -> Sequence[str]:
        """Names of the ``kelpye.plugins`` entry points."""
        return sorted(self._entry_points)

    def enabled(self) -> Sequence[str]:
        return list(self._enabled)

    def rank(self, plugin: str) -> tuple[int, int]:
        """Owner order between Plugins, lowest first: the ``user`` Plugin,
        then Plugins by activation, the latest first, then the core.
        Fixed for an owner's life (Keymaps sort by it once)."""
        if plugin == "user":
            return (0, 0)
        if plugin == "core":
            return (2, 0)
        return (1, -self._enable_seq.get(plugin, 0))

    def config_site(self, owner: Owner) -> tuple[str | None, int | None]:
        """``Provenance.file`` and ``line`` for a write ``owner`` makes now:
        for the ``user`` Plugin while a config file loads, the innermost
        frame of the user's config code (None, None
        otherwise)."""
        file = config_file.get()
        if file is None or not owner.is_user:
            return None, None
        frame = sys._getframe(1)
        while frame is not None:
            shown = self._config_code(frame.f_code.co_filename)
            if shown is not None:
                self._starter_wrote |= _is_starter(frame.f_code.co_filename)
                return shown or file, frame.f_lineno
            frame = frame.f_back
        return file, None

    def _config_code(self, filename: str) -> str | None:
        """How the user's config code file ``filename`` is shown: its path
        relative to the config directory, ``"starter.py"``, or ``""``
        for code passed as a function (``run_init``'s ``init``, named by
        ``config_file``). None for any other file."""
        if _is_starter(filename):
            return "starter.py"
        if self._config_dir is not None and filename.startswith(f"{self._config_dir}{os.sep}"):
            return filename[len(str(self._config_dir)) + 1:]
        if self._init is not None and not filename.startswith(_PACKAGES):
            return ""
        return None

    @property
    def includes_starter(self) -> bool:
        """``init.py`` ran the starter configuration as part of itself."""
        return self.starter is None and self._starter_wrote

    def plugin_class(self, name: str) -> type[Plugin]:
        """The enabled Plugin class named ``name``; KeyError if it isn't enabled."""
        return self._enabled[name][0]

    def owner(self, name: str) -> Owner:
        """The enabled Plugin's owner; KeyError if it isn't enabled."""
        return self._enabled[name][1]

    def describe(self, name: str) -> str:
        """Where a Plugin comes from: its class if enabled, else its entry point."""
        ep = self._entry_points.get(name)
        dist = getattr(ep, "dist", None)
        package = f" from {dist.name} {dist.version}" if dist is not None else ""
        if name in self._enabled:
            cls = self._enabled[name][0]
            return f"{cls.__module__}:{cls.__qualname__}{package}"
        return f"{ep.value}{package}" if ep is not None else "?"

    # --- loading the configuration ---------------------------------------------

    async def run_init(self, init: Init | None, config_dir: Path | None) -> InitReport:
        """Load the configuration at startup: ``init`` (or ``config_dir/init.py``)
        as the ``user`` Plugin.

        With no ``init.py`` to run (none there, or ``--no-init``) the
        ``user`` Plugin runs the starter, and nothing is written. If loading
        fails, what it registered is removed, the core runs the starter
        instead, and the Init Report holds the traceback and is shown to the
        first Client.
        """
        self._init, self._config_dir = init, config_dir
        self.core.notifications.begin_load()
        self.discover_entry_points()
        rule = self._rule(self._entry_points.values())
        error: str | None
        try:
            load = self._load()
        except Exception:  # noqa: BLE001 - shown to the user in the Init Report
            error = traceback.format_exc()
        else:
            error = await self._activate(load)
            if error is None:
                self._good = load
        outcome: Outcome = "ok"
        if error is not None:
            log.error("init failed:\n%s", error)
            await self._reset_user()
            await self._fallback("init.py failed")
            outcome = "starter"
        self._hashes = self._config_hashes(rule)
        libraries.track(rule, sys.modules)
        await self._load_ended("startup", None)
        self._check_offers_all()
        self._check_keys()
        report = InitReport("startup", outcome, plugins=tuple(self._enabled), error=error, starter=self.starter,
                            includes_starter=self.includes_starter,
                            unknown_permissions=self._unknown_permissions(),
                            warnings=self.core.notifications.end_load())
        self._publish(report, client=None, show=not report.ok or bool(report.warnings))
        if error is not None:
            self.core.notifications.notify(self.core.owner, f"init.py failed; see {INIT_REPORT}", Level.WARNING)
        return report

    async def _load_ended(self, kind: Literal["startup", "reload"], cause: EventId | None) -> None:
        """Publish ``LoadEnded`` and deliver it, so what its callbacks warn is in the Init Report."""
        self.core.publish(LoadEnded(scope=GLOBAL_PATH, kind=kind), source="core", cause=cause)
        await self.core.bus.drain()

    @property
    def reloading(self) -> bool:
        return self._reloading

    def start_reload(self, *, asked_by: str, approved_by: str | None, client: ClientState | None,
                     cause: EventId | None = None) -> asyncio.Task[InitReport]:
        """Start ``config-reload`` as a core task, which nobody's C-g or
        closing cancels. Clients' input waits until it ends. The Init
        Report is shown on ``client`` (else on the next Client to attach).
        ``cause``, the ``config-reload`` run's ``CommandInvoked``, is
        ``LoadEnded``'s. Raises RuntimeError while a Reload is running.
        """
        if self._reloading:
            raise RuntimeError("config-reload is already running")
        self._reloading = True
        self.idle.clear()
        self.core.agents.withdraw_asks()  # an answer would be for a provider the Reload replaces
        return self.core.spawn_detached(self._run_reload(asked_by, approved_by, client, cause), name="config-reload")

    async def _run_reload(self, asked_by: str, approved_by: str | None, client: ClientState | None,
                          cause: EventId | None) -> InitReport:
        self.core.notifications.begin_load()
        try:
            with self.core.tracer.span("reload", owner="core") as span:
                span.set_core("kelpye.reload.asked_by", asked_by)
                if approved_by is not None:
                    span.set_core("kelpye.reload.approved_by", approved_by)
                with self.core.buffer_types.held(), self.core.view_types.held():  # choose once, with the new Configuration in place
                    report = await self._reload(asked_by, approved_by)
                    await self.core.workspaces.reread()
                await self._load_ended("reload", cause)
                self._check_offers_all()
                self._check_keys()
            report = replace(report, starter=self.starter, includes_starter=self.includes_starter, warnings=self.core.notifications.end_load())
            self._publish(report, client=client, show=True)
            self.core.python.reloaded()
            await self.core.bus.drain()
            return report
        finally:
            self.core.notifications.end_load()
            self._reloading = False
            self.idle.set()
            self.core.agents.tools_changed()

    async def _reload(self, asked_by: str, approved_by: str | None) -> InitReport:
        tracer = self.core.tracer
        restart = libraries.stale()
        old_entry_points = self._entry_points

        def report(outcome: Outcome, **fields: Any) -> InitReport:
            return InitReport("reload", outcome, plugins=tuple(self._enabled), asked_by=asked_by,
                              approved_by=approved_by, restart=restart,
                              sessions=tuple(s.label for s in self.core.agents.sessions),
                              terminals=self.core.terminals.running(),
                              unknown_permissions=self._unknown_permissions(), **fields)

        # Load: the new code is imported while the old still runs.
        with tracer.span("reload.load", owner="core"):
            importlib.invalidate_caches()
            self.discover_entry_points()
            rule = self._rule([*old_entry_points.values(), *self._entry_points.values()])
            snapshot = ModuleSnapshot.take(rule)
            snapshot.purge()
            try:
                load = self._load()
            except Exception:  # noqa: BLE001 - shown to the user in the Init Report
                failure = traceback.format_exc()
                changed = changed_files(self._hashes, self._config_hashes(rule, snapshot.saved))
                snapshot.restore()
                self._entry_points = old_entry_points
                return report("unchanged", changed=changed, error=failure, not_reloaded=snapshot.not_reloaded)

        old_good, self._good = self._good, None
        old_classes = [cls for cls, _ in self._enabled.values()]
        with tracer.span("reload.teardown", owner="core"):
            await self._reset_user(save=True)
        with tracer.span("reload.activate", owner="core"):
            error = await self._activate(load)
        hashes = self._config_hashes(rule)
        changed = changed_files(self._hashes, self._config_hashes(rule, snapshot.saved))
        not_reloaded = snapshot.not_reloaded

        if error is None:
            self._forget_taken()
            self._good = load
            self._hashes = hashes
            libraries.track(rule, sys.modules)
            refs = weak_refs([*snapshot.saved.values(), *old_classes])
            del snapshot, old_classes, old_good
            return report("ok", changed=changed, leaks=survivors(refs), not_reloaded=not_reloaded)

        log.error("config-reload failed:\n%s", error)
        with tracer.span("reload.rollback", owner="core"):
            await self._reset_user()
            snapshot.restore()
            self._entry_points = old_entry_points
            outcome: Outcome = "rolled back"
            if old_good is not None and await self._activate(old_good) is None:
                self._good = old_good
            else:
                if old_good is not None:
                    await self._reset_user()
                await self._fallback("the previous configuration failed too" if old_good is not None
                                     else "init.py failed")
                outcome = "starter"
        self._forget_taken()
        return report(outcome, changed=changed, error=error, not_reloaded=not_reloaded)

    def changed_since_load(self) -> list[str]:
        """The configuration's files whose contents changed since the
        running load read them, relative to the config directory where
        they are in it."""
        now = self._config_hashes(self._rule(self._entry_points.values()))
        out = []
        for path in changed_files(self._hashes, now):
            if self._config_dir is not None and path.is_relative_to(self._config_dir):
                out.append(str(path.relative_to(self._config_dir)))
            else:
                out.append(str(path))
        return out

    def _rule(self, entry_points: Iterable[importlib.metadata.EntryPoint]) -> PurgeRule:
        """What a Reload imports again: the top-level packages of these
        entry points' modules, and modules in the config directory."""
        packages = {ep.module.partition(".")[0] for ep in entry_points}
        return PurgeRule(frozenset(packages), self._config_dir)

    def _init_path(self) -> Path | None:
        """``config_dir/init.py``; None if there is none to run."""
        if self._config_dir is None:
            return None
        path = self._config_dir / "init.py"
        return path if path.is_file() else None

    def _config_hashes(self, rule: PurgeRule, old: Mapping[str, object] | None = None) -> dict[Path, str]:
        """The configuration's files as they are now: its modules' (loaded
        now, or in ``old``, the previous load's) and the init files. A
        missing ``init.py`` is ``""``, so one that appears or goes is a change."""
        files = matching_files(rule, {**(old or {}), **sys.modules})
        if self.starter is not None:
            files.append(STARTER)
        if self._init is None and self._config_dir is not None:
            init = self._config_dir / "init.py"
            return {init: "", **sha256_files([*files, init])}
        return sha256_files(files)

    def _load(self) -> _Load:
        """Run the module body of ``init.py`` (or, with none to run, the
        starter's), so its imports happen, and return its ``activate``."""
        if self._init is not None:
            return _Load(self._init)
        path = self._init_path()
        if path is None:
            reason = ("--no-init" if self._config_dir is None
                      else f"no init.py in {self._config_dir}; {starter_config_save.name} writes one")
            return _Load(self._exec(STARTER, "kelpye_starter", "starter.py"), reason)
        return _Load(self._exec(path, "kelpye_user_init", "init.py"))

    def _exec(self, path: Path, module: str, file: str) -> Init:
        """``activate`` of the config file at ``path``, compiled from source,
        so no bytecode cache is written next to the user's config."""
        with run_as(self.user), _config_file(file):
            source = path.read_text(encoding="utf-8")
            namespace: dict[str, Any] = {"__name__": module, "__file__": str(path)}
            exec(compile(source, str(path), "exec"), namespace)  # noqa: S102 - the user's own trusted config
        activate = namespace.get("activate")
        if activate is None:
            raise AttributeError(f"{path} defines no activate(api)")
        return activate  # type: ignore[no-any-return]

    async def _activate(self, load: _Load) -> str | None:
        """Run ``load`` as the ``user`` Plugin; the traceback if it raised."""
        self.starter = load.starter
        self._starter_wrote = False
        self._disabled_offers.clear()
        file = "init.py" if load.starter is None else "starter.py"
        try:
            with run_as(self.user), _config_file(file), self.core.tracer.span("plugin.activate", owner="user"):
                result = load.activate(self.user_api)
                if inspect.isawaitable(result):
                    await result
        except Exception:  # noqa: BLE001 - shown to the user in the Init Report
            return traceback.format_exc()
        return None

    async def _fallback(self, reason: str) -> None:
        """Run the starter for the user, so there is always a working editor.
        It is run from source again, so it imports the modules in place now."""
        self.starter = reason
        try:
            error = await self._activate(_Load(self._exec(STARTER, "kelpye_starter", "starter.py"), reason))
        except Exception:  # noqa: BLE001 - a broken install still gets a bare core
            error = traceback.format_exc()
        if error is not None:
            log.error("the starter configuration failed:\n%s", error)

    async def _reset_user(self, *, save: bool = False) -> None:
        """Unload every Plugin and the ``user`` Plugin, and start a fresh one."""
        await self.close(save=save)
        self.user = Owner("user", layer="user")
        self.user_api = UserApiImpl(self.core, self.user, GLOBAL)

    def save_starter(self) -> Path:
        """Write ``INIT_TEMPLATE`` as ``config_dir/init.py`` and return its path:
        the directory made 0700 if new, the file created exclusively and
        never through a symlink. ValueError if there is one already, or no
        config directory."""
        config_dir = self._config_dir
        if config_dir is None:
            raise ValueError(NO_CONFIG_DIR)
        path = config_dir / "init.py"
        source = INIT_TEMPLATE.read_bytes()
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        dfd = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fd = os.open("init.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
        except FileExistsError:
            raise ValueError(f"{path} already exists; it was left as it is") from None
        finally:
            os.close(dfd)
        with os.fdopen(fd, "wb") as f:
            f.write(source)
        return path

    # --- the Init Report ---------------------------------------------------------

    def _publish(self, report: InitReport, *, client: ClientState | None, show: bool) -> None:
        """Write ``report`` into ``*init*`` and, with ``show``, show it on
        ``client``, or on the next Client to attach."""
        self.report = report
        text = report.render()
        buffer = self.report_buffer
        if buffer is None or buffer.closed:
            self.report_buffer = self.core.buffers.create_unowned(INIT_REPORT, text=text, read_only=True,
                                                                  history=False)
        else:
            buffer.reset_text(text)
        if not show:
            return
        if client is not None and not client.closed:
            self.show_report(client)
        else:
            self._show_on_attach = True

    def attached(self, client: ClientState) -> None:
        """A Client attached: show it a report still waiting to be seen."""
        if self._show_on_attach:
            self._show_on_attach = False
            self.show_report(client)

    def show_report(self, client: ClientState) -> None:
        """Show ``*init*`` in a Floating View that takes focus. ``q``
        (``init-report-close``, in a Keymap of that View, so it wins over
        any View Type's) and C-g close it, and focus goes back."""
        buffer = self.report_buffer
        if buffer is None or buffer.closed:
            return
        layout = client.layout
        for view in layout.floats():
            if view.buffer is buffer:
                layout.focus(view)
                return
        core = self.core
        with run_as(core.owner):
            view = layout.float(buffer, AtCenter(), width=0.8, focus=True)
            scoped = RegistrarImpl(core, core.owner, view.scope)
            scoped.keymap.bind(KeyBind("q", init_report_close))

            def on_key(r: EventRecord[KeyInput]) -> None:
                if r.event.chord == C_G and layout.contains(view):
                    layout.close(view)

            scoped.subscribe(KeyInput, on_key)

    def close_report(self, client: ClientState) -> None:
        """Close ``client``'s Floating Views of ``*init*``."""
        for view in list(client.layout.floats()):
            if view.buffer is self.report_buffer:
                client.layout.close(view)

    # --- enable and disable ----------------------------------------------------

    def enable(self, plugin: type[Plugin], config: dict[str, Any], by: Owner) -> None:
        """``UserApi.enable``; ``by`` writes ``config``."""
        name = _name(plugin)
        current = self._enabled.get(name)
        if current is not None:
            _check_same(current[0], plugin)
            self._apply_config(name, config, by)
            return
        if name in self._activating:
            raise ValueError(f"Plugin {name!r} requires itself")
        self._activating.add(name)
        try:
            for req in plugin.requires:
                self.enable(req, {}, by)
            owner = Owner(name)
            self._enable_seq[name] = next(self._seq)
            api = PluginApiImpl(self.core, owner, GLOBAL)
            try:
                with run_as(owner), self.core.tracer.span("plugin.activate", owner=name):
                    result = plugin().activate(api)
                    if inspect.isawaitable(result):
                        _discard(result)
                        raise TypeError(f"{name}.activate must not be async; start async work with spawn_task")
                self._check_offers(plugin)
            except BaseException:
                owner.close()
                raise
            self._enabled[name] = (plugin, owner)
        finally:
            self._activating.discard(name)
        self._apply_config(name, config, by)

    def _check_offers(self, plugin: type[Plugin]) -> None:
        """Raise unless ``plugin``'s offered defaults are well-formed and its
        ``agent_permissions`` name only Permissions it registers (see ``Plugin``)."""
        if not isinstance(plugin.keys, tuple) or not all(isinstance(o, KeyOffer) for o in plugin.keys):
            raise TypeError(f"{plugin.name}.keys must be a tuple of KeyOffer")
        problem = self._foreign_permission(plugin)
        if problem is not None:
            raise ValueError(problem)

    def _foreign_permission(self, plugin: type[Plugin]) -> str | None:
        """What is wrong with ``plugin.agent_permissions``: a key naming a
        Permission another owner registers or declares, or a pattern matching
        one. So overriding a Command never changes what agents may do with it."""
        rules = check_rules(plugin.agent_permissions)
        owned = self.core.commands.names_owned_by(plugin.name, _package(plugin)) | self.core.extensions.tools_owned_by(plugin.name)
        registered = {p.name for p in self.core.agent_permissions.all()}
        for key in rules:
            if key == Glob("*"):
                return f"{plugin.name}.agent_permissions can't set '*': it covers every Permission"
            if not isinstance(key, Glob):
                if key.name not in owned:
                    return f"{plugin.name}.agent_permissions names {key.name!r}, which isn't {plugin.name}'s own"
                continue
            foreign = sorted(n for n in registered - owned if key.matches(n))
            if foreign or not any(key.matches(n) for n in owned):
                return (f"{plugin.name}.agent_permissions' {key.pattern!r} matches "
                        f"{', '.join(foreign[:5]) or 'none of its own Permissions'}")
        return None

    def bind_keys(self, plugins: Sequence[type[Plugin]], by: Owner) -> list[KeyConflict]:
        """``UserApi.bind_keys`` for ``by``: the core's offers (in its first
        call only), then each Plugin's in enable order, so a later one wins a conflict."""
        check_configuration_write("bind keys")
        for plugin in plugins:
            name = _name(plugin)
            if name not in self._enabled or self._enabled[name][0] is not plugin:
                raise ValueError(f"{name} isn't enabled: enable it before binding its keys")
        ordered = sorted({_name(p): p for p in plugins}.values(), key=lambda p: self._enable_seq[_name(p)])
        sources: list[tuple[str, tuple[KeyOffer, ...]]] = [(p.name, p.keys) for p in ordered]
        if self._core_keys_for is not by:
            self._core_keys_for = by
            sources.insert(0, ("core", CORE_KEYS))
        binds: dict[_Target, dict[KeySequence, tuple[KeyBind, str]]] = {}
        defaults: dict[_Target, tuple[KeyDefault, str]] = {}
        conflicts: list[KeyConflict] = []
        for source, offers in sources:
            for offer, scope in ((o, s) for o in offers for s in o.scopes):
                target = (scope, offer.group)
                table = binds.setdefault(target, {})
                for e in offer.entries:
                    if isinstance(e, KeyDefault):
                        old = defaults.get(target)
                        if old is not None and old[0] != e:
                            conflicts.append(KeyConflict((), offer.group, scope, source, old[1]))
                        defaults[target] = (e, source)
                        continue
                    n = len(e.keys)
                    for keys in [k for k in table if k[:n] == e.keys or e.keys[:len(k)] == k]:
                        kb, was = table.pop(keys)
                        if kb != e:
                            conflicts.append(KeyConflict(keys, offer.group, scope, source, was))
                    table[e.keys] = (e, source)
        with self.core.tracer.span("key.bind_offers", owner=by.name):
            for (scope, group), table in binds.items():
                km = self.core.keys.keymap(by, scope, group)
                places = {place.keys for place in km.places()}
                by_source: dict[str, list[KeyBind]] = {}
                for kb, source in table.values():
                    if kb.keys in places:  # init.py says these keys lead to a group: keep that
                        conflicts.append(KeyConflict(kb.keys, group, scope, by.name, source))
                        continue
                    by_source.setdefault(source, []).append(kb)
                for source, entries in by_source.items():
                    for kb in entries:  # an offer bound by an earlier call that this one replaces
                        was = km.offered(kb.keys)
                        if was is not None and was[0] != source and was[1] != kb:
                            conflicts.append(KeyConflict(kb.keys, group, scope, source, was[0]))
                    try:
                        km.bind_offered(source, entries)
                    except ValueError:  # what init.py bound before clashes: keep it, offer the rest
                        for kb in entries:
                            try:
                                km.bind_offered(source, [kb])
                            except ValueError:
                                conflicts.append(KeyConflict(kb.keys, group, scope, by.name, source))
            for (scope, group), (default, source) in defaults.items():
                self.core.keys.keymap(by, scope, group).set_default_offered(source, default.command, default.keys)
        for c in conflicts:
            where = f"{c.group.name} group, " if c.group is not None else ""
            what = format_keys(c.keys) if c.keys else "the default"
            self.core.notifications.notify(
                by, f"{what} ({where}{c.scope}): keeping {c.kept}'s, not {c.dropped}'s offer", Level.WARNING)
        return conflicts

    def _check_keys(self) -> None:
        """At a load's end, warn for each binding whose Command nothing
        provides and each group with bindings that no key leads to."""
        for line in self.core.keys.unregistered():
            self.core.notifications.notify(self.core.user, line, Level.WARNING)
        for group in self.core.keys.unplaced():
            self.core.notifications.notify(self.core.user, f"the {group.name} group has keys but init.py places "
                                           "it nowhere, so they can't be typed", Level.WARNING)

    def _check_offers_all(self) -> None:
        """At a load's end, warn for an enabled Plugin's pattern that now
        also matches a Permission registered after it was enabled."""
        for cls, owner in self._enabled.values():
            problem = self._foreign_permission(cls)
            if problem is not None:
                self.core.notifications.notify(owner, problem, Level.WARNING)

    def _apply_config(self, name: str, config: dict[str, Any], by: Owner) -> None:
        if not config:
            return
        values = self.core.settings.values_for(by, GLOBAL)
        for key, value in config.items():
            setting = self.core.settings.find(f"{name}.{key}")
            if setting is None:
                raise KeyError(f"{name}.{key}")
            with run_as(by):
                values.set(setting, value)

    def disable(self, plugin: type[Plugin]) -> None:
        name = _name(plugin)
        current = self._enabled.get(name)
        if current is None:
            return
        _check_same(current[0], plugin)
        for dependent in reversed(list(self._enabled)):
            entry = self._enabled.get(dependent)
            if entry is not None and name in (_name(r) for r in entry[0].requires):
                self.disable(entry[0])
        cls, owner = self._enabled.pop(name)
        with self.core.view_types.held():
            owner.close()
        self.core.keys.withdraw(name)
        self._disabled_offers.update(k.name for k in cls.agent_permissions if not isinstance(k, Glob))

    def _unknown_permissions(self) -> tuple[str, ...]:
        """``InitReport.unknown_permissions``: not the rules a Plugin offered
        before this load disabled it, which name nothing on purpose."""
        return tuple(k for k in self.core.agent_permissions.unknown_keys() if k not in self._disabled_offers)

    async def close(self, *, save: bool = False) -> None:
        """Unload every Plugin and the ``user`` Plugin: their tasks are
        cancelled and awaited while all of them are still loaded, then with
        ``save`` they save what they keep, then they are closed newest first,
        the ``user`` Plugin last."""
        await self.core.stop_tasks([*(owner for _, owner in self._enabled.values()), self.user])
        if save:
            self._save_kept()
        for name in reversed(list(self._enabled)):
            _, owner = self._enabled.pop(name)
            owner.close()
        self.user.close()

    # --- state kept over a Reload ------------------------------------------------

    def keep(self, owner: Owner, save: Callable[[], bytes]) -> bytes | None:
        """``PluginApi.keep``."""
        name = owner.name
        if name not in self._activating or running() is not owner or name in self._savers:
            raise RuntimeError("keep is called once, from Plugin.activate")
        self._savers[name] = save
        owner.track(lambda: self._savers.pop(name, None))
        return self._kept.get(name) if self._reloading else None

    def _save_kept(self) -> None:
        for name, save in self._savers.items():
            _, owner = self._enabled[name]
            self._kept.pop(name, None)
            try:
                with run_as(owner), self.core.tracer.span("plugin.keep", owner=name):
                    value = save()
                    if not isinstance(value, bytes):
                        raise TypeError(f"keep takes bytes, not {type(value).__name__}")
                    self._kept[name] = value
            except Exception:  # noqa: BLE001 - one Plugin's state must not stop the Reload
                log.exception("%s couldn't save its state", name)
                self.core.notifications.notify(owner, "couldn't save its state, so this Reload loses it", Level.WARNING)

    def _forget_taken(self) -> None:
        """A Reload ended: the loaded Plugins have what was kept for them."""
        for name in self._enabled:
            self._kept.pop(name, None)

    # --- patches -----------------------------------------------------------------

    def patch(self, obj: Any, attr: str, wrapper: Callable[[Any], Any]) -> None:
        original = getattr(obj, attr)
        own = vars(obj) if hasattr(obj, "__dict__") else {}
        had, previous = attr in own, own.get(attr)
        replacement = wrapper(original)
        setattr(obj, attr, replacement)
        owner_name = obj.__qualname__ if isinstance(obj, type) else type(obj).__qualname__
        module = obj.__module__ if isinstance(obj, type) else type(obj).__module__
        record = Patch(f"{module}.{owner_name}.{attr}", original, replacement)
        self._patches.append(record)

        def undo() -> None:
            if had:
                setattr(obj, attr, previous)
            else:
                delattr(obj, attr)
            self._patches.remove(record)

        self.user.track(undo)

    def patches(self) -> Sequence[Patch]:
        return list(self._patches)


@functools.cache
def _is_starter(filename: str) -> bool:
    """``filename`` (a code object's) is the shipped starter, however its path is spelled."""
    return filename == str(STARTER) or (filename.endswith(STARTER.name) and Path(filename).resolve() == STARTER)


@contextmanager
def _config_file(name: str) -> Generator[None]:
    """Record ``name`` with the Setting values and bindings made inside."""
    token = config_file.set(name)
    try:
        yield
    finally:
        config_file.reset(token)


def _package(plugin: type[Plugin]) -> str:
    """The package a Plugin's declarations are in: the one its class is
    defined in, or that module itself at the top level."""
    module = plugin.__module__
    if hasattr(sys.modules.get(module), "__path__"):
        return module
    return module.rpartition(".")[0] or module


def _name(plugin: Any) -> str:
    """The name of a Plugin class, which identifies it once enabled."""
    if not (isinstance(plugin, type) and issubclass(plugin, Plugin)):
        raise TypeError(f"expected a Plugin class, got {plugin!r}")
    name = getattr(plugin, "name", None)
    if not isinstance(name, str) or not name or name in RESERVED:
        raise ValueError(f"invalid Plugin name: {name!r}")
    return name


def _check_same(enabled: type[Plugin], plugin: type[Plugin]) -> None:
    """Raise unless ``plugin`` is the enabled class."""
    if plugin is not enabled:
        raise ValueError(
            f"a different Plugin named {enabled.name!r} is enabled: "
            f"{enabled.__module__}.{enabled.__qualname__}, not {plugin.__module__}.{plugin.__qualname__}"
        )


def _discard(awaitable: Awaitable[Any]) -> None:
    close = getattr(awaitable, "close", None)
    if close is not None:
        close()
