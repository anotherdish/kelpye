"""Installed packages and the user's answers about them, in ``<state>/packages``:

- ``packages.json``: one ``Record`` per package name (``state_file.py``).
- ``plans/<digest>.json``: approved lockfiles not installed yet.
- ``trees/<digest>/``: installed trees, never changed once there.
- ``leases/<digest>``: locked (shared) by each process running from a tree
  for as long as it lives (``launch.py``), and (exclusive) to remove one.
- ``staging/``: npm's working directories and trees being removed.

Trees are added, switched and removed under ``packages.json``'s lock, so
cores sharing the directory agree on which is current. A process that takes
a lease checks afterwards that its tree is still current, so a tree is
never removed from under one that is starting.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import shutil
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from kelpye.implementations.packages.npm import LOCK, NpmFailed, Plan, read_plan
from kelpye.implementations.state_file import StateFile
from kelpye.interfaces.runtime.requirement import KEEP_UNWANTED

FILE = "packages.json"
VERSION = 1
ABANDONED = timedelta(days=1)
"""How old a staging directory is before it is taken to be a dead core's."""


@dataclass(frozen=True, slots=True)
class Installed:
    digest: str
    version: str
    bins: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Record:
    """``approved``: the digest of a plan to install. ``denied``: the version
    refused as an update, or ``""`` for the package itself, None for neither."""

    current: Installed | None = None
    approved: str | None = None
    denied: str | None = None
    wanted: datetime | None = None


type Records = dict[str, Record]


class PackageStore:
    def __init__(self, dir: Path, report: Callable[[str], None]) -> None:
        self.dir = dir
        self._file = StateFile[Records](dir / FILE, decode=_decode, encode=_encode, empty=dict,
                                        consequence="no package is approved or installed", report=report)

    @property
    def staging(self) -> Path:
        return self.dir / "staging"

    def record(self, name: str) -> Record:
        """``name``'s record now, whichever core wrote it."""
        return self._file.read().get(name, Record())

    def installed(self, name: str) -> Plan | None:
        """What is installed of ``name``, from its own lockfile; None when nothing usable is."""
        current = self.record(name).current
        return None if current is None else self._plan(name, self.dir / "trees" / current.digest / LOCK, current.digest)

    def approved(self, name: str) -> Plan | None:
        """The plan the user approved for ``name`` that isn't installed yet."""
        digest = self.record(name).approved
        return None if digest is None else self._plan(name, self.dir / "plans" / f"{digest}.json", digest)

    def _plan(self, name: str, path: Path, digest: str) -> Plan | None:
        try:
            plan = read_plan(name, json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, NpmFailed):
            return None
        return plan if plan.tree.digest == digest else None

    def approve(self, plan: Plan) -> None:
        def change(r: Record) -> Record:
            plans = self.dir / "plans"
            plans.mkdir(mode=0o700, exist_ok=True)
            (plans / f"{plan.tree.digest}.json").write_text(json.dumps(plan.lock), encoding="utf-8")
            return replace(r, approved=plan.tree.digest, denied=None)

        self._change(plan.name, change)

    def deny(self, plan: Plan) -> None:
        self._change(plan.name, lambda r: replace(
            r, approved=None, denied="" if r.current is None else plan.tree.version))

    def adopt(self, plan: Plan, staged: Path) -> None:
        """Make the tree installed in ``staged`` the current one."""
        def change(r: Record) -> Record:
            trees = self.dir / "trees"
            trees.mkdir(mode=0o700, exist_ok=True)
            if not (trees / plan.tree.digest).exists():  # else another core was first
                os.rename(staged, trees / plan.tree.digest)
            return replace(r, current=Installed(plan.tree.digest, plan.tree.version, plan.bins), approved=None,
                           denied=None)

        self._change(plan.name, change)
        shutil.rmtree(staged, ignore_errors=True)

    def _change(self, name: str, change: Callable[[Record], Record]) -> None:
        self._file.update(lambda records: {**records, name: change(records.get(name, Record()))})

    def sweep(self, wanted: Collection[str], now: datetime) -> None:
        """Forget packages not ``wanted`` for ``KEEP_UNWANTED``, and remove the
        trees no record names and no process runs from."""
        removed: list[Path] = []

        def change(records: Records) -> Records:
            kept: Records = {}
            for name, r in records.items():
                if name in wanted or r.wanted is None:
                    r = replace(r, wanted=now)
                if r.wanted is not None and now - r.wanted <= KEEP_UNWANTED:
                    kept[name] = r
            live = {r.current.digest for r in kept.values() if r.current is not None}
            for tree in _entries(self.dir / "trees"):
                if tree.name not in live and self._unused(tree):
                    self.staging.mkdir(mode=0o700, exist_ok=True)
                    trash = self.staging / secrets.token_hex(8)
                    os.rename(tree, trash)
                    removed.append(trash)
            approved = {f"{r.approved}.json" for r in kept.values()}
            for plan in _entries(self.dir / "plans"):
                if plan.name not in approved:
                    plan.unlink(missing_ok=True)
            return kept

        if not self.dir.exists():
            return
        self._file.update(change)
        for work in _entries(self.staging):
            try:
                if now.timestamp() - work.stat().st_mtime > ABANDONED.total_seconds():
                    removed.append(work)
            except FileNotFoundError:
                pass
        for path in removed:
            shutil.rmtree(path, ignore_errors=True)

    def _unused(self, tree: Path) -> bool:
        leases = self.dir / "leases"
        leases.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(leases / tree.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        finally:
            os.close(fd)
        return True


def _entries(dir: Path) -> list[Path]:
    return list(dir.iterdir()) if dir.is_dir() else []


def _encode(records: Records) -> dict[str, Any]:
    return {"version": VERSION, "packages": {name: {
        "current": None if r.current is None else
        {"digest": r.current.digest, "version": r.current.version, "bins": dict(r.current.bins)},
        "approved": r.approved, "denied": r.denied, "wanted": None if r.wanted is None else r.wanted.isoformat(),
    } for name, r in sorted(records.items())}}


def _decode(raw: Any) -> Records:
    if not isinstance(raw, Mapping) or raw.get("version") != VERSION:
        raise ValueError(f"it isn't a version {VERSION} packages file")
    out: Records = {}
    for name, r in raw["packages"].items():
        c, wanted = r["current"], r["wanted"]
        out[name] = Record(None if c is None else Installed(_digest(c["digest"]), c["version"], dict(c["bins"])),
                           None if r["approved"] is None else _digest(r["approved"]), r["denied"],
                           None if wanted is None else datetime.fromisoformat(wanted))
    return out


def _digest(text: Any) -> str:
    """It names files, so it is only ever a hash."""
    if not isinstance(text, str) or len(text) != 64 or not set(text) <= set("0123456789abcdef"):
        raise ValueError("a digest isn't a sha256")
    return text
