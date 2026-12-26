"""Resolving and installing npm packages.

``Npm.resolve`` makes a lockfile without installing anything; ``read_plan``
checks it; ``Npm.install`` runs ``npm ci`` from it. What is relied on of npm
(11.13, checked against the registry; tests/integration has the test):

- ``install --package-lock-only`` writes a version 3 lockfile naming every
  package with its tarball URL and sha512, and downloads no tarball to run.
- ``--before`` with a tag takes the newest version at or below that tag
  published by then, for dependencies too.
- ``ci`` installs exactly the lockfile, fails when a tarball doesn't match
  its integrity, and leaves the lockfile alone.
- Flags beat ``npm_config_*`` variables and every ``.npmrc``.

npm runs with an environment made from scratch, in an empty directory,
with both its config files empty. The package names, kelpye's IP address and
npm's own User-Agent reach the registry; nothing else leaves.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from kelpye.interfaces.runtime.requirement import LockedPackage, PackageTree

REGISTRY = "https://registry.npmjs.org/"
LOCK = "package-lock.json"
RESOLVE_SECONDS = 120
INSTALL_SECONDS = 900
MAX_ERROR = 300
_ENV = ("HOME", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
        "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR")
_ROOT = {"name": "kelpye-package", "version": "0.0.0", "private": True}
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")
_PATH = re.compile(r"(?:(?:^|/)node_modules/(?:@[A-Za-z0-9_][\w.-]*/)?[A-Za-z0-9_][\w.-]*)+")


class NpmFailed(Exception):
    """In words for the user."""


@dataclass(frozen=True, slots=True)
class Plan:
    """A checked lockfile. ``bins`` maps the package's commands to files
    under its own directory."""

    name: str
    lock: Mapping[str, Any]
    tree: PackageTree
    bins: Mapping[str, str]


def read_plan(name: str, lock: Any) -> Plan:
    """Raises NpmFailed for a lockfile that isn't exactly registry tarballs
    with sha512 hashes, or doesn't install ``name``."""
    try:
        return _plan(name, lock)
    except (KeyError, TypeError, AttributeError) as e:
        raise NpmFailed(f"npm made a lockfile kelpye doesn't understand ({e!r:.100})") from None


def _plan(name: str, lock: Any) -> Plan:
    if lock["lockfileVersion"] != 3:
        raise NpmFailed(f"npm made a version {lock['lockfileVersion']!r:.20} lockfile, not 3")
    packages: list[LockedPackage] = []
    for path, entry in lock["packages"].items():
        if path == "":
            continue
        shown = entry.get("name") or path.rpartition("node_modules/")[2]
        if not _PATH.fullmatch(path):
            raise NpmFailed(f"{path!r:.80} isn't a package's place")
        if entry.get("link") or entry.get("hasShrinkwrap"):
            raise NpmFailed(f"{shown} isn't pinned by the lockfile")
        integrity = entry.get("integrity") or ""
        if not entry.get("inBundle"):  # else it comes inside its parent's tarball
            if not str(entry.get("resolved", "")).startswith(REGISTRY):
                raise NpmFailed(f"{shown} doesn't come from the npm registry")
            if not integrity.startswith("sha512-"):
                raise NpmFailed(f"{shown} has no sha512 hash")
        packages.append(LockedPackage(str(shown), str(entry["version"]), integrity))
    main = lock["packages"][f"node_modules/{name}"]
    bins: dict[str, str] = {}
    for bin, file in main.get("bin", {}).items():
        path = PurePosixPath(file)
        if path.is_absolute() or ".." in path.parts:
            raise NpmFailed(f"{name}'s command {bin!r:.80} is outside the package")
        bins[bin] = str(path)
    digest = hashlib.sha256(_canonical(lock)).hexdigest()
    return Plan(name, lock, PackageTree(digest, str(main["version"]), tuple(packages)), bins)


def _canonical(lock: Mapping[str, Any]) -> bytes:
    return json.dumps(lock, sort_keys=True, separators=(",", ":")).encode()


def newer(a: str, b: str) -> bool:
    """Version ``a`` comes after ``b`` in semver's order; False for one that isn't semver."""
    x, y = _VERSION.fullmatch(a), _VERSION.fullmatch(b)
    if x is None or y is None:
        return False
    return _order(x) > _order(y)


def _order(m: re.Match[str]) -> tuple[Any, ...]:
    # A release comes after its prereleases; numeric parts come before others.
    pre = m[4]
    parts = () if pre is None else tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (int(m[1]), int(m[2]), int(m[3]), pre is None, parts)


def find_program(name: str) -> str | None:
    """``name``'s absolute path on PATH, never through a relative entry,
    which would depend on the directory kelpye was started in."""
    return shutil.which(name, path=_path())


def _path() -> str:
    return os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p))


class Npm:
    """Runs npm in directories of its own under ``staging``, with its cache in ``cache``."""

    def __init__(self, staging: Path, cache: Path) -> None:
        self._staging, self._cache = staging, cache

    async def resolve(self, name: str, before: datetime | None = None) -> Plan:
        """The latest version of ``name``, or the latest published ``before``,
        dependencies included. Raises NpmFailed."""
        work = self._fresh(_ROOT)
        try:
            cutoff = [] if before is None else [f"--before={before.isoformat()}"]
            await self._run(work, ["install", "--package-lock-only", "--save-exact", *cutoff], [f"{name}@latest"],
                            RESOLVE_SECONDS)
            return read_plan(name, _read_lock(work))
        finally:
            await asyncio.to_thread(shutil.rmtree, work, ignore_errors=True)

    async def install(self, plan: Plan) -> Path:
        """Install ``plan`` in a directory of its own, for the caller to move
        or remove. Raises NpmFailed."""
        work = self._fresh({**_ROOT, "dependencies": plan.lock["packages"][""]["dependencies"]})
        try:
            (work / LOCK).write_text(json.dumps(plan.lock), encoding="utf-8")
            await self._run(work, ["ci"], [], INSTALL_SECONDS)
            if read_plan(plan.name, _read_lock(work)).tree.digest != plan.tree.digest:
                raise NpmFailed("npm changed the lockfile while installing")
            home = (work / "node_modules" / plan.name).resolve()
            for bin, file in plan.bins.items():
                entry = (home / file).resolve()
                if not (entry.is_file() and entry.is_relative_to(home)):
                    raise NpmFailed(f"{plan.name}'s command {bin!r:.80} is missing")
            return work
        except BaseException:
            await asyncio.to_thread(shutil.rmtree, work, ignore_errors=True)
            raise

    def _fresh(self, manifest: Mapping[str, Any]) -> Path:
        self._staging.mkdir(mode=0o700, parents=True, exist_ok=True)
        work = self._staging / secrets.token_hex(8)
        work.mkdir(mode=0o700)
        (work / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
        for config in ("user.npmrc", "global.npmrc"):  # npm refuses one file for both
            (work / config).touch()
        return work

    async def _run(self, work: Path, command: Sequence[str], operands: Sequence[str], seconds: float) -> None:
        npm = find_program("npm")
        if npm is None or find_program("node") is None:
            raise NpmFailed("npm and node must be on PATH")
        flags = ["--ignore-scripts", "--no-audit", "--no-fund", "--no-bin-links", "--no-update-notifier",
                 "--loglevel=error", f"--registry={REGISTRY}", f"--cache={self._cache}",
                 f"--userconfig={work / 'user.npmrc'}", f"--globalconfig={work / 'global.npmrc'}"]
        env = {"PATH": _path(), **{k: v for k in _ENV if (v := os.environ.get(k)) is not None}}
        process = await asyncio.create_subprocess_exec(
            npm, *command, *flags, *operands, cwd=work, env=env, start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            async with asyncio.timeout(seconds):
                _, err = await process.communicate()
        except TimeoutError:
            raise NpmFailed(f"npm took over {seconds:.0f} seconds") from None
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
        if process.returncode:
            text = " ".join(err.decode("utf-8", "replace").replace("npm error", " ").split())
            raise NpmFailed(f"npm failed: {text[:MAX_ERROR] or f'exit status {process.returncode}'}")


def _read_lock(work: Path) -> Any:
    try:
        return json.loads((work / LOCK).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise NpmFailed(f"npm made no usable lockfile: {e}") from None
