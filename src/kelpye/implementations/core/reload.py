"""The pieces of ``config-reload`` that don't touch the core: which modules a
Reload imports again, taking them out of ``sys.modules`` and putting them
back, file fingerprints, objects left over from the previous load, and the
Init Report. ``PluginManager`` (plugins.py) runs the Reload itself.

What a Reload imports again (``PurgeRule``): every module under the
top-level package of an installed Plugin's ``kelpye.plugins`` entry point, and
every module whose file is in the config directory. Never ``kelpye`` itself,
the standard library or ``__main__``; compiled extension modules can't be
imported twice, so they are kept and reported as not reloaded.
"""

from __future__ import annotations

import gc
import hashlib
import importlib.machinery
import os
import sys
import weakref
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

EXTENSION_SUFFIXES = tuple(importlib.machinery.EXTENSION_SUFFIXES)

type Modules = MutableMapping[str, ModuleType | None]


def module_file(module: object) -> Path | None:
    """The file a module was loaded from, or None (builtins, namespace packages)."""
    file = getattr(module, "__file__", None)
    return Path(file) if isinstance(file, str) and file else None


def is_extension(module: object) -> bool:
    file = getattr(module, "__file__", None)
    return isinstance(file, str) and file.endswith(EXTENSION_SUFFIXES)


def is_stdlib(name: str) -> bool:
    return name.partition(".")[0] in sys.stdlib_module_names


@dataclass(frozen=True, slots=True)
class PurgeRule:
    """Which modules belong to the configuration: under one of ``packages``
    (top-level names) or loaded from a file in ``config_dir``."""

    packages: frozenset[str]
    config_dir: Path | None

    def matches(self, name: str, module: object) -> bool:
        top = name.partition(".")[0]
        if top == "kelpye" or name == "__main__" or is_stdlib(name):
            return False
        if top in self.packages:
            return True
        if self.config_dir is None:
            return False
        file = getattr(module, "__file__", None)
        return isinstance(file, str) and file.startswith(f"{self.config_dir}{os.sep}")


class ModuleSnapshot:
    """The configuration's modules as they were before a Reload. ``purge``
    takes them out of ``sys.modules`` so the next import runs their code
    again; ``restore`` puts them back and drops whatever the attempt
    imported in their place, so the old code runs as before.
    """

    def __init__(self, rule: PurgeRule, modules: Modules) -> None:
        self._rule = rule
        self._modules = modules
        found = [(n, m) for n, m in list(modules.items()) if m is not None and rule.matches(n, m)]
        self.saved: dict[str, ModuleType] = {n: m for n, m in found if not is_extension(m)}
        self.not_reloaded: tuple[str, ...] = tuple(sorted(n for n, m in found if is_extension(m)))

    @classmethod
    def take(cls, rule: PurgeRule, modules: Modules | None = None) -> ModuleSnapshot:
        """Note the modules ``rule`` matches in ``modules`` (``sys.modules``)."""
        return cls(rule, modules if modules is not None else sys.modules)  # type: ignore[arg-type]

    def purge(self) -> None:
        for name in self.saved:
            self._modules.pop(name, None)

    def restore(self) -> None:
        """Put the saved modules back, and each one back on its parent package."""
        modules = self._modules
        for name, m in list(modules.items()):
            if name not in self.saved and m is not None and self._rule.matches(name, m) and not is_extension(m):
                del modules[name]
        modules.update(self.saved)
        for name, m in self.saved.items():
            parent, _, child = name.rpartition(".")
            package = modules.get(parent) if parent else None
            if package is not None:
                setattr(package, child, m)


def matching_files(rule: PurgeRule, modules: Mapping[str, object]) -> list[Path]:
    """The source files of the loaded modules ``rule`` matches."""
    return [file for name, m in list(modules.items())
            if m is not None and rule.matches(name, m) and not is_extension(m) and (file := module_file(m)) is not None]


_digests: dict[Path, tuple[tuple[int, int], str]] = {}  # by (mtime_ns, size): files rarely change


def sha256_file(path: Path) -> str | None:
    """The file's SHA-256, or None if it can't be read. Kept per process
    and read again only when the file's ``stat`` changes."""
    st = _stat(path)
    if st is None:
        return None
    known = _digests.get(path)
    if known is not None and known[0] == st:
        return known[1]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
    _digests[path] = (st, digest)
    return digest


def sha256_files(paths: Iterable[Path]) -> dict[Path, str]:
    out: dict[Path, str] = {}
    for p in paths:
        digest = sha256_file(p)
        if digest is not None:
            out[p] = digest
    return out


def changed_files(before: Mapping[Path, str], after: Mapping[Path, str]) -> tuple[Path, ...]:
    """Files read by both loads whose contents differ."""
    return tuple(sorted(p for p, h in after.items() if p in before and before[p] != h))


@dataclass(slots=True)
class _Stamp:
    mtime_ns: int
    size: int
    sha256: str | None  # filled the first time the file is seen unchanged


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


class Fingerprints:
    """What library files (kelpye itself and third-party code: modules a
    Reload doesn't import again, outside the standard library) looked like
    when this process first saw them imported, to tell which changes need a
    restart. Recording is a ``stat``; a file's hash is taken the first time
    a check finds it unchanged, and later confirms that a changed ``stat``
    is a changed file, not a touched one.
    """

    def __init__(self) -> None:
        self._stamps: dict[Path, _Stamp] = {}
        self._seen: set[str] = set()  # module names already looked at

    def track(self, rule: PurgeRule, modules: Mapping[str, object]) -> None:
        """Start tracking the library files of modules imported since the last call."""
        for name, m in list(modules.items()):
            if name in self._seen:
                continue
            self._seen.add(name)
            file = module_file(m)
            if file is None or m is None or name == "__main__" or is_stdlib(name) or rule.matches(name, m):
                continue
            if file not in self._stamps and (st := _stat(file)) is not None:
                self._stamps[file] = _Stamp(st[0], st[1], None)

    def stale(self) -> tuple[Path, ...]:
        """Tracked files whose contents changed since they were first tracked."""
        out = []
        for p, stamp in self._stamps.items():
            st = _stat(p)
            if st == (stamp.mtime_ns, stamp.size):
                if stamp.sha256 is None:
                    stamp.sha256 = sha256_file(p)
                continue
            digest = sha256_file(p) if st is not None else None
            if digest is not None and digest == stamp.sha256:
                assert st is not None
                stamp.mtime_ns, stamp.size = st  # touched, not changed
                continue
            out.append(p)
        return tuple(sorted(out))


libraries = Fingerprints()
"""This process's library files: like ``sys.modules``, one per process."""


def weak_refs(objects: Iterable[Any]) -> list[weakref.ref[Any]]:
    return [weakref.ref(o) for o in objects]


def survivors(refs: Iterable[weakref.ref[Any]]) -> tuple[str, ...]:
    """After a full collection, what is still alive of the objects ``refs`` point to."""
    gc.collect()
    out = []
    for r in refs:
        o = r()
        if o is None:
            continue
        if isinstance(o, ModuleType):
            out.append(f"module {o.__name__}")
        elif isinstance(o, type):
            out.append(f"class {o.__module__}.{o.__qualname__}")
        else:
            out.append(repr(o))
        del o
    return tuple(out)


type Outcome = Literal["ok", "unchanged", "rolled back", "starter"]
"""``ok``: the files loaded. ``unchanged``: the new code didn't import, so
the running configuration was left alone. ``rolled back``: the new
configuration failed to activate and the previous one runs again.
``starter``: the starter configuration runs in its place."""

_OUTCOMES: dict[str, str] = {
    "ok": "loaded",
    "unchanged": "failed; the new code didn't load, so the running configuration is unchanged",
    "rolled back": "failed; rolled back to the previous configuration",
    "starter": "failed; running the starter configuration (kelpye_core_plugins/starter.py)",
}


@dataclass(frozen=True, slots=True)
class InitReport:
    """What one load of the configuration did, at startup or by ``config-reload``."""

    kind: Literal["startup", "reload"]
    outcome: Outcome
    plugins: tuple[str, ...] = ()
    asked_by: str | None = None
    approved_by: str | None = None
    changed: tuple[Path, ...] = ()
    error: str | None = None
    leaks: tuple[str, ...] = ()
    restart: tuple[Path, ...] = ()
    not_reloaded: tuple[str, ...] = ()
    sessions: tuple[str, ...] = ()
    """Agent Sessions attached through the Reload; what they created survives it."""
    terminals: tuple[str, ...] = ()
    """Live terminals whose programs ran on through the Reload."""
    unknown_permissions: tuple[str, ...] = ()
    """Exact ``agent.permissions`` keys that name no registered Command or Agent Tool (a typo, or a Plugin not enabled)."""
    warnings: tuple[tuple[str, str], ...] = ()
    """WARNING and ERROR notifications raised during the load: (Plugin, text)."""
    starter: str | None = None
    """Why the starter configuration runs in place of ``init.py``, if it does."""
    includes_starter: bool = False
    """``init.py`` ran the starter configuration as part of itself."""

    @property
    def ok(self) -> bool:
        return self.outcome == "ok"

    def render(self) -> str:
        lines = [f"kelpye {self.kind}: {_OUTCOMES[self.outcome]}"]
        if self.asked_by is not None:
            approved = f", approved by {self.approved_by}" if self.approved_by is not None else ""
            lines.append(f"Asked by {self.asked_by}{approved}")
        if self.starter is not None:
            lines.append(f"Running the starter configuration: {self.starter}")
        if self.includes_starter:
            lines.append("init.py runs the starter configuration (kelpye_core_plugins/starter.py), then its own lines")
        lines.append("Plugins enabled: " + (", ".join(self.plugins) if self.plugins else "none"))

        def section(title: str, items: Iterable[object]) -> None:
            items = list(items)
            if items:
                lines.extend(("", title, *(f"  {i}" for i in items)))

        section("Changed files:", self.changed)
        if self.error is not None:
            lines.extend(("", "Error:", self.error.rstrip(), "",
                          "Fix the file and run config-reload to load it again; there is no need to restart kelpye."))
        section("Still referenced from the previous load (may be harmless):", self.leaks)
        section("Changed, but only a restart loads them (kelpye or a library):", self.restart)
        section("Not reloaded (compiled extension modules):", self.not_reloaded)
        section("Kept, with what they created (Agent Sessions):", self.sessions)
        section("Still running (terminals):", self.terminals)
        section("agent.permissions keys that name no Command or Agent Tool:", self.unknown_permissions)
        section("Warnings and errors:", (f"{plugin}: {message}" for plugin, message in self.warnings))
        lines.append("")
        lines.append("Close with q or C-g.")
        return "\n".join(lines) + "\n"
