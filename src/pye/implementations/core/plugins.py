"""Installed and enabled Plugins, the ``user`` Plugin, ``system-init.py``,
the starter ``init.py``, ``*init errors*`` and ``UserApi.patch`` (ADR 0002,
ADR 0005, ADR 0017).

Installed isn't enabled: ``pye.plugins`` entry points are listed by name
without importing them, for describe-plugins. A Plugin runs only when
configuration imports its class and passes it to ``UserApi.enable``.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import logging
import os
import traceback
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pye.implementations.core.owners import Owner, config_file, run_as
from pye.implementations.core.registrar import PluginApiImpl, UserApiImpl
from pye.interfaces.config.scope import USER
from pye.interfaces.runtime.plugin import Patch, Plugin, UserApi

if TYPE_CHECKING:
    from pye.implementations.core.buffer import BufferImpl
    from pye.implementations.core.core import Core

log = logging.getLogger("pye.plugins")

ENTRY_POINT_GROUP = "pye.plugins"
RESERVED = frozenset({"user", "core"})
"""Owner names no Plugin may take: the user's config and the core's own Commands."""
INIT_ERRORS = "*init errors*"
SYSTEM_INIT = Path(__file__).resolve().parents[2] / "system-init.py"
"""The default configuration shipped in the core package (ADR 0017)."""

STARTER = '''"""Your pye configuration: pye runs activate(api) when it starts.

api.system_init() applies pye's defaults, which enable the bundled Plugins
(editing, evil, which-key, completion) and bind the SPC leader. Read them in
    {system_init}
Delete that line to start from a bare core and configure everything here.
Later settings win, and describe-setting shows which file set a value.
"""

from __future__ import annotations

from pye.interfaces.runtime.plugin import UserApi
from pye.interfaces.ui.keymap import KeyBind  # noqa: F401 - for the binding below
from pye.plugins import EvilPlugin, WhichKeyPlugin


def activate(api: UserApi) -> None:
    api.system_init()

    # A few overrides to try (remove the #):
    # api.enable(EvilPlugin, escape_keys="jj")  # leave insert state with jj
    # api.enable(EvilPlugin, clipboard="none")  # keep yanks out of the system clipboard
    # api.disable(WhichKeyPlugin)
    # api.state_keymap("normal").bind(KeyBind("SPC f r", "revert-buffer"))
'''


class PluginManager:
    def __init__(self, core: Core) -> None:
        self.core = core
        self.user = Owner("user")
        self.user_api = UserApiImpl(core, self.user, USER)
        self.init_error: BufferImpl | None = None
        self.notice: str | None = None
        """Said in the first Client's Echo Area, e.g. that a starter init.py was written."""
        self.system_init_ran = False
        self._entry_points: dict[str, importlib.metadata.EntryPoint] = {}
        self._enabled: dict[str, tuple[type[Plugin], Owner]] = {}  # activation order
        self._activating: set[str] = set()
        self._patches: list[Patch] = []

    # --- installed and enabled ---------------------------------------------------

    def discover_entry_points(self) -> None:
        """Note every ``pye.plugins`` entry point by name, importing nothing."""
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            self._entry_points.setdefault(ep.name, ep)

    def installed(self) -> Sequence[str]:
        """Names of the ``pye.plugins`` entry points."""
        return sorted(self._entry_points)

    def enabled(self) -> Sequence[str]:
        return list(self._enabled)

    def describe(self, name: str) -> str:
        """Where a Plugin comes from: its class if enabled, else its entry point."""
        ep = self._entry_points.get(name)
        dist = getattr(ep, "dist", None)
        package = f" from {dist.name} {dist.version}" if dist is not None else ""
        if name in self._enabled:
            cls = self._enabled[name][0]
            return f"{cls.__module__}:{cls.__qualname__}{package}"
        return f"{ep.value}{package}" if ep is not None else "?"

    # --- the user Plugin -------------------------------------------------------

    async def run_init(self, init: Callable[[UserApi], None | Awaitable[None]] | None, config_dir: Path | None) -> bool:
        """Run ``init`` (or ``config_dir/init.py``) as the ``user`` Plugin.

        A missing ``init.py`` is first written as a starter. The core runs
        ``system-init.py`` itself when there is no ``init.py`` to run
        (``--no-init``) or when ``init`` raised before calling
        ``system_init``. If ``init`` raised, what it registered is removed
        first, ``*init errors*`` holds the traceback, and this returns False.
        """
        self.system_init_ran = False
        path: Path | None = None
        if init is None:
            if config_dir is None:
                await self._fallback()
                return True
            path = config_dir / "init.py"
            if not path.exists():
                self._write_starter(config_dir)
            if not path.is_file():
                await self._fallback()
                return True
            init = _load_init(path)
        token = config_file.set("init.py")
        try:
            with run_as(self.user), self.core.tracer.span("plugin.activate", owner="user"):
                result = init(self.user_api)
                if inspect.isawaitable(result):
                    await result
        except Exception:  # noqa: BLE001 - shown to the user in *init errors*
            text = traceback.format_exc()
            log.error("init failed:\n%s", text)
            self._unload_all()
            self.user.close()
            self.user = Owner("user")
            self.user_api = UserApiImpl(self.core, self.user, USER)
            where = f"in {path}" if path is not None else "in init"
            body = (f"pye's configuration raised an error {where}, so pye started with only its defaults\n"
                    f"(system-init.py). Fix the file and restart pye.\n\n{text}")
            self.init_error = self.core.buffers.create_unowned(INIT_ERRORS, text=body, read_only=True)
            self.notice = f"init.py failed; see {INIT_ERRORS}"
            await self._fallback()
            return False
        finally:
            config_file.reset(token)
        return True

    async def _fallback(self) -> None:
        """Run system-init.py for the user, so there is always a working editor."""
        self.system_init_ran = False
        try:
            with run_as(self.user), self.core.tracer.span("plugin.activate", owner="user"):
                self.system_init(self.user_api)
        except Exception:  # noqa: BLE001 - a broken install still gets a bare core
            log.exception("system-init.py failed")

    def system_init(self, api: UserApi) -> None:
        """``UserApi.system_init``: run the shipped ``system-init.py`` once."""
        if self.system_init_ran:
            return
        self.system_init_ran = True
        token = config_file.set("system-init.py")
        try:
            _load_init(SYSTEM_INIT, "pye_system_init")(api)
        finally:
            config_file.reset(token)

    def _write_starter(self, config_dir: Path) -> None:
        """Write the starter ``init.py``: the directory made 0700 if new, the
        file created exclusively and never through a symlink, never overwritten."""
        try:
            config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            dfd = os.open(config_dir, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fd = os.open("init.py", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
            finally:
                os.close(dfd)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(STARTER.format(system_init=SYSTEM_INIT))
        except OSError as e:
            log.warning("couldn't write a starter init.py in %s: %s", config_dir, e)
            return
        self.notice = f"Wrote a starter {config_dir / 'init.py'}; edit it to configure pye"

    # --- enable and disable ----------------------------------------------------

    def enable(self, plugin: type[Plugin], config: dict[str, Any]) -> None:
        name = _name(plugin)
        current = self._enabled.get(name)
        if current is not None:
            _check_same(current[0], plugin)
            self._apply_config(name, config)
            return
        if name in self._activating:
            raise ValueError(f"Plugin {name!r} requires itself")
        self._activating.add(name)
        try:
            for req in plugin.requires:
                self.enable(req, {})
            owner = Owner(name)
            api = PluginApiImpl(self.core, owner, USER)
            try:
                with run_as(owner), self.core.tracer.span("plugin.activate", owner=name):
                    result = plugin().activate(api)
                    if inspect.isawaitable(result):
                        _discard(result)
                        raise TypeError(f"{name}.activate must not be async; start async work with spawn_task")
            except BaseException:
                owner.close()
                raise
            self._enabled[name] = (plugin, owner)
        finally:
            self._activating.discard(name)
        self._apply_config(name, config)

    def _apply_config(self, name: str, config: dict[str, Any]) -> None:
        if not config:
            return
        values = self.core.settings.values_for(self.user, USER)
        for key, value in config.items():
            setting = self.core.settings.find(f"{name}.{key}")
            if setting is None:
                raise KeyError(f"{name}.{key}")
            with run_as(self.user):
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
        _, owner = self._enabled.pop(name)
        owner.close()

    def _unload_all(self) -> None:
        for name in reversed(list(self._enabled)):
            _, owner = self._enabled.pop(name)
            owner.close()

    def close(self) -> None:
        """Unload Plugins newest first, then the ``user`` Plugin."""
        self._unload_all()
        self.user.close()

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


def _name(plugin: Any) -> str:
    """The name of a Plugin class, which identifies it once enabled."""
    if not (isinstance(plugin, type) and issubclass(plugin, Plugin)):
        raise TypeError(f"expected a Plugin class, got {plugin!r}")
    name = getattr(plugin, "name", None)
    if not isinstance(name, str) or not name or name in RESERVED:
        raise ValueError(f"invalid Plugin name: {name!r}")
    return name


def _check_same(enabled: type[Plugin], plugin: type[Plugin]) -> None:
    """Raise unless ``plugin`` is the enabled class, or a reloaded copy of it
    (the same module and qualified name, as when init.py is run again)."""
    if plugin is enabled:
        return
    if (plugin.__module__, plugin.__qualname__) == (enabled.__module__, enabled.__qualname__):
        return
    raise ValueError(
        f"a different Plugin named {enabled.name!r} is enabled: "
        f"{enabled.__module__}.{enabled.__qualname__}, not {plugin.__module__}.{plugin.__qualname__}"
    )


def _load_init(path: Path, module: str = "pye_user_init") -> Callable[[UserApi], None | Awaitable[None]]:
    """``activate`` of the config file at ``path``, compiled from source each
    run, so no bytecode cache is written next to the user's config."""

    def init(api: UserApi) -> None | Awaitable[None]:
        source = path.read_text(encoding="utf-8")
        namespace: dict[str, Any] = {"__name__": module, "__file__": str(path)}
        exec(compile(source, str(path), "exec"), namespace)  # noqa: S102 - the user's own trusted config
        activate = namespace.get("activate")
        if activate is None:
            raise AttributeError(f"{path} defines no activate(api)")
        return activate(api)  # type: ignore[no-any-return]

    return init


def _discard(awaitable: Awaitable[Any]) -> None:
    close = getattr(awaitable, "close", None)
    if close is not None:
        close()
