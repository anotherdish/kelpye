"""Requirements, core side (interfaces/runtime/requirement.py).

``refresh`` asks every enabled Plugin what it needs, after each load and
whenever a GLOBAL Setting changes, and queues the packages to look at: all
of them after a load, which is when updates are looked for, else only newly
wanted ones. One detached task works the queue off, each package in turn
going through ``_package``.

Spans ``requirements.resolve`` and ``requirements.install`` time npm;
which package is in ``RequirementChanged``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import check_configuration_write, run_as
from kelpye.implementations.packages import launch
from kelpye.implementations.packages.npm import Npm, NpmFailed, Plan, find_program, newer
from kelpye.implementations.packages.store import PackageStore
from kelpye.interfaces import commands as declared
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.events import EventRecord, LoadEnded, SettingChanged
from kelpye.interfaces.runtime.requirement import (
    AUTO_MIN_AGE,
    NpmPackage,
    Program,
    Requirement,
    RequirementChanged,
    RequirementNotReady,
    RequirementPhase,
    RequirementStatus,
    UpdatePolicy,
    Want,
)
from kelpye.interfaces.ui.notification import Ack, Level
from kelpye.interfaces.ui.prompt import USER, Candidate

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.requirements")

OFFLINE_ENV = "KELPYE_OFFLINE"
NOTIFICATION = "requirements"


class _GlobalSettings:
    """Implements ``GlobalSettings``."""

    def __init__(self, core: Core) -> None:
        self._core = core

    def get[T](self, setting: Setting[T]) -> T:
        if setting.read_at != "global":
            raise ValueError(f"{setting.name} can differ by directory, so it can't decide what is installed")
        return self._core.settings.get(setting)


class RequirementsImpl:
    """Implements ``Requirements``."""

    def __init__(self, core: Core) -> None:
        self._core = core
        self._store = None if core.state_dir is None else PackageStore(core.state_dir / "packages", self._report)
        self._npm = None if self._store is None else Npm(self._store.staging, self._store.dir / "npm-cache")
        self._answers: dict[str, Sequence[Requirement]] = {}  # each Plugin's latest
        self._status: dict[Requirement, RequirementStatus] = {}
        self._offers: dict[str, Plan] = {}
        """The plan each package's ``candidate`` shows."""
        self._queue: dict[str, bool] = {}
        """Packages to look at, and whether to look for updates of them."""
        self._working = False
        self._told: frozenset[str] = frozenset()
        core.bus.subscribe(LoadEnded, self._load_ended, owner=core.owner, within=GLOBAL)
        core.bus.subscribe(SettingChanged, self._setting_changed, owner=core.owner, within=GLOBAL)
        self._loaded = False

    def _report(self, text: str) -> None:
        self._core.notifications.notify(self._core.owner, text, Level.WARNING)

    # --- Requirements --------------------------------------------------------------

    def status(self) -> Sequence[RequirementStatus]:
        return list(self._status.values())

    def command(self, requirement: Requirement, *args: str) -> tuple[str, ...]:
        status = self._status.get(requirement)
        program = find_program(requirement.name if isinstance(requirement, Program) else "node")
        if status is None or not status.ready or program is None:
            raise RequirementNotReady(requirement, status)
        if isinstance(requirement, Program):
            return (program, *args)
        assert self._store is not None
        return (sys.executable, "-I", str(Path(launch.__file__)), str(self._store.dir), requirement.name,
                requirement.bin, program, *args)

    # --- what is wanted ---------------------------------------------------------------

    def _load_ended(self, _: EventRecord[LoadEnded]) -> None:
        self._loaded = True
        self.refresh(updates=True)

    def _setting_changed(self, r: EventRecord[SettingChanged]) -> None:
        if self._loaded and r.event.at == GLOBAL and not self._core.plugins.reloading:
            self.refresh(updates=False)

    def refresh(self, *, updates: bool) -> None:
        wanted = self._wanted()
        for gone in [r for r in self._status if r not in wanted]:
            del self._status[gone]
            self._core.publish(RequirementChanged(scope=GLOBAL_PATH, requirement=gone, status=None), source="core")
        for r, wants in wanted.items():
            old = self._status.get(r)
            if isinstance(r, Program):
                found = find_program(r.name) is not None
                self._put(RequirementStatus(
                    r, wants, found, RequirementPhase.IDLE if found else RequirementPhase.MISSING,
                    detail="" if found else f"{r.name} isn't on PATH"))
            elif old is None:
                self._put(self._look(RequirementStatus(r, wants, False, RequirementPhase.CHECKING)))
                self._queue.setdefault(r.name, True)
            else:
                self._put(replace(old, wanted_by=wants))
        # In the order declared, so lists don't depend on what was wanted first.
        self._status = {r: self._status[r] for r in wanted}
        if updates:
            self._queue.update(dict.fromkeys(self._names(), True))
        self._work(sweep=updates)

    def _wanted(self) -> dict[Requirement, tuple[Want, ...]]:
        plugins, settings = self._core.plugins, _GlobalSettings(self._core)
        answers: dict[str, Sequence[Requirement]] = {}
        for name in plugins.enabled():
            try:
                with run_as(plugins.owner(name)):
                    found = tuple(plugins.plugin_class(name).requirements(settings))
                if not all(isinstance(r, (NpmPackage, Program)) for r in found):
                    raise TypeError("it returned something that isn't a Requirement")
            except Exception as e:  # noqa: BLE001 - a Plugin's own code
                found = self._answers.get(name, ())
                self._core.notifications.notify(self._core.owner, f"{name}.requirements failed: {e}", Level.WARNING,
                                                key=f"requirements-{name}"[:64])
            answers[name] = found
        self._answers = answers
        wanted: dict[Requirement, tuple[Want, ...]] = {}
        for name, found in answers.items():
            for r in found:
                wanted[r] = (*wanted.get(r, ()), Want(name, r.reason))
        return wanted

    def _names(self) -> list[str]:
        return list(dict.fromkeys(r.name for r in self._status if isinstance(r, NpmPackage)))

    # --- status ------------------------------------------------------------------------

    def _put(self, status: RequirementStatus) -> None:
        if self._status.get(status.requirement) != status:
            self._status[status.requirement] = status
            self._core.publish(RequirementChanged(scope=GLOBAL_PATH, requirement=status.requirement, status=status),
                               source="core")

    def _look(self, status: RequirementStatus) -> RequirementStatus:
        """``status`` with what is installed now."""
        r = status.requirement
        plan = self._store.installed(r.name) if self._store is not None else None
        ready = plan is not None and isinstance(r, NpmPackage) and r.bin in plan.bins
        return replace(status, installed=None if plan is None else plan.tree, ready=ready)

    def _phase(self, name: str, phase: RequirementPhase, detail: str = "", offer: Plan | None = None) -> None:
        if offer is None:
            self._offers.pop(name, None)
        else:
            self._offers[name] = offer
        for r, s in list(self._status.items()):
            if isinstance(r, NpmPackage) and r.name == name:
                self._put(self._look(replace(s, phase=phase, detail=detail,
                                             candidate=None if offer is None else offer.tree)))

    # --- reconciling ----------------------------------------------------------------------

    def _work(self, *, sweep: bool = False) -> None:
        if not self._working and (self._queue or sweep):
            self._working = True
            self._core.spawn_detached(self._run(sweep), name="requirements")

    async def _run(self, sweep: bool) -> None:
        try:
            if sweep and self._store is not None:
                try:
                    await asyncio.to_thread(self._store.sweep, self._names(), datetime.now(UTC))
                except OSError as e:
                    self._report(f"couldn't clean up {self._store.dir}: {e}")
            while self._queue:
                name = next(iter(self._queue))
                updates = self._queue.pop(name)
                if name not in self._names():
                    continue
                try:
                    await self._package(name, updates)
                except (NpmFailed, OSError) as e:
                    self._phase(name, RequirementPhase.FAILED, str(e), self._offers.get(name))
                except Exception as e:
                    log.exception("reconciling %s failed", name)
                    self._phase(name, RequirementPhase.FAILED, f"unexpected error: {e!r:.200}", self._offers.get(name))
            self._tell()
        finally:
            self._working = False

    async def _package(self, name: str, updates: bool) -> None:
        store, npm = self._store, self._npm
        if store is None or npm is None:
            raise NpmFailed("this kelpye keeps no state, so it installs nothing")
        current = store.installed(name)
        offline = os.environ.get(OFFLINE_ENV, "0") not in ("", "0")
        if offline or (current is not None and not updates and store.approved(name) is None):
            if current is None:
                raise NpmFailed(f"{OFFLINE_ENV} is set")
            self._phase(name, RequirementPhase.IDLE)
            return
        approved = store.approved(name)
        if approved is not None:
            await self._install(store, npm, approved)
            return
        self._phase(name, RequirementPhase.CHECKING)
        auto = current is not None and self._core.settings.get(core_settings.PLUGINS_UPDATES) is UpdatePolicy.AUTO
        with self._core.tracer.span("requirements.resolve", owner="core"):
            plan = await npm.resolve(name, datetime.now(UTC) - AUTO_MIN_AGE if auto else None)
        version = plan.tree.version
        for r in self._status:
            if isinstance(r, NpmPackage) and r.name == name and r.bin not in plan.bins:
                raise NpmFailed(f"{name} {version} has no command {r.bin!r}")
        denied = store.record(name).denied
        if current is not None and (version == current.tree.version
                                    or (auto and not newer(version, current.tree.version))):
            self._phase(name, RequirementPhase.IDLE)
        elif denied == ("" if current is None else version):
            self._phase(name, RequirementPhase.DENIED, "you denied it", plan)
        elif auto:
            store.approve(plan)
            await self._install(store, npm, plan)
        else:
            self._phase(name, RequirementPhase.AWAITING_APPROVAL, "run requirements-review to approve it", plan)

    async def _install(self, store: PackageStore, npm: Npm, plan: Plan) -> None:
        self._phase(plan.name, RequirementPhase.INSTALLING, offer=plan)
        with self._core.tracer.span("requirements.install", owner="core") as span:
            span.set("packages", len(plan.tree.packages))
            staged = await npm.install(plan)
            await asyncio.to_thread(store.adopt, plan, staged)
        self._phase(plan.name, RequirementPhase.IDLE)

    def _tell(self) -> None:
        """One notification for everything waiting for the user, raised again
        only when that changes."""
        lines: list[str] = []
        problem = False
        for s in self._status.values():
            name, who = s.requirement.name, ", ".join(w.plugin for w in s.wanted_by)
            if s.phase is RequirementPhase.AWAITING_APPROVAL and s.candidate is not None:
                what = f"update {name} to" if s.installed is not None else f"install {name}"
                lines.append(f"{who} wants to {what} {s.candidate.version}: requirements-review")
            elif not s.ready and s.phase in (RequirementPhase.MISSING, RequirementPhase.FAILED):
                problem = True
                lines.append(f"{who} needs {name}: {s.detail}")
        if frozenset(lines) != self._told and lines:
            self._core.notifications.notify(self._core.owner, "\n".join(lines)[:4096],
                                            Level.WARNING if problem else Level.INFO, key=NOTIFICATION, ack=Ack.MANUAL)
        self._told = frozenset(lines)

    # --- the user's answers ---------------------------------------------------------------

    def answer(self, name: str, digest: str, *, approve: bool) -> None:
        """Record the user's answer about the offer they were shown. Raises
        ValueError when it has been replaced since."""
        check_configuration_write("approve packages")
        plan = self._offers.get(name)
        if plan is None or plan.tree.digest != digest or self._store is None:
            raise ValueError(f"{name} changed while you were deciding; review it again")
        if approve:
            self._store.approve(plan)
            self._queue[name] = True
            self._work()
        else:
            self._store.deny(plan)
            self._phase(name, RequirementPhase.DENIED, "you denied it", plan)


REVIEWED = (RequirementPhase.AWAITING_APPROVAL, RequirementPhase.DENIED, RequirementPhase.FAILED)


def register(core: Core) -> None:
    @implements(declared.requirements_list)
    def list_requirements() -> list[dict[str, Any]]:
        def tree(t: Any) -> dict[str, Any] | None:
            return None if t is None else {
                "version": t.version, "digest": t.digest,
                "packages": [{"name": p.name, "version": p.version} for p in t.packages]}

        return [{
            "kind": "npm" if isinstance(s.requirement, NpmPackage) else "program", "name": s.requirement.name,
            "ready": s.ready, "phase": s.phase.value, "detail": s.detail,
            "wanted_by": [{"plugin": w.plugin, "reason": w.reason} for w in s.wanted_by],
            "installed": tree(s.installed), "candidate": tree(s.candidate),
        } for s in core.requirements.status()]

    @implements(declared.requirements_review)
    async def review_requirements(ctx: CommandContext) -> str:
        check_configuration_write("approve packages")
        offers = {s.requirement.name: s for s in core.requirements.status()
                  if s.candidate is not None and s.phase in REVIEWED}
        if not offers:
            return "No package is waiting for approval."
        candidates = []
        for name, s in offers.items():
            assert s.candidate is not None
            was = f"now {s.installed.version}" if s.installed is not None else "not installed"
            why = "; ".join(f"{w.plugin}: {w.reason}" for w in s.wanted_by)
            others = len(s.candidate.packages) - 1
            candidates.append(Candidate(f"{name} {s.candidate.version}", (name, s.candidate.digest),
                                        f"{was}, {s.phase.value}, {others} dependencies. {why}"))
        picked = await ctx.prompt.pick("Packages (mark several, or pick one): ", candidates, multi=True, answerer=USER)
        if not picked.values:
            return "Nothing changed."
        names = ", ".join(name for name, _ in picked.values)
        approve = await ctx.prompt.choose(
            f"{names}, which will run as you: ", [Candidate("cancel", None), Candidate("approve", True),
                                                  Candidate("deny", False)], answerer=USER)
        if not isinstance(approve, bool):
            return "Nothing changed."
        for name, digest in picked.values:
            core.requirements.answer(name, digest, approve=approve)
        return f"{'Installing' if approve else 'Denied'} {names}."

    for fn in (list_requirements, review_requirements):
        core.commands.register(fn, core.owner)
