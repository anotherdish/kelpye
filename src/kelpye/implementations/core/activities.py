"""Registered Activities and their live runs (``runtime/activity.py``).

A run is a child Owner of the Plugin that began it, at the Activity's
Scope, so its cleanup is the Owner's. ``scopes`` is the part of every
View's path the live runs add (``ViewImpl.scope``).
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner, actor
from kelpye.implementations.core.registrar import ChildRegistrarImpl
from kelpye.interfaces.config.scope import GLOBAL, Provenance, ScopePath, ScopeRef
from kelpye.interfaces.runtime.activity import Activity, EndReason, RunInfo
from kelpye.interfaces.runtime.events import ActivityEnded, ActivityStarted
from kelpye.interfaces.runtime.trace import Label

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


@dataclass(eq=False, slots=True)
class _Registered:
    activity: Activity
    owner: Owner


@dataclass(eq=False, slots=True)
class _Run:
    registrar: ActivityRunImpl
    info: RunInfo
    reason: EndReason = field(default=EndReason.OWNER_GONE)


class ActivityRunImpl(ChildRegistrarImpl):
    """``ActivityRun``."""

    def __init__(self, core: Core, owner: Owner, activity: Activity) -> None:
        super().__init__(core, owner, activity.scope)
        self.run: _Run | None = None  # set by ``ActivitiesImpl.begin``

    @property
    def info(self) -> RunInfo:
        assert self.run is not None
        return self.run.info

    def close(self) -> None:
        run = self.run
        if run is None or self._owner.closed:
            return
        run.reason = EndReason.CLOSED
        with self._core.tracer.span("activity.end", owner=self._owner.name, activity=Label(run.info.activity.name)):
            self._owner.close()


class ActivitiesImpl:
    """Implements ``Activities``, plus registering and beginning."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._registered: dict[str, _Registered] = {}
        self._runs: list[_Run] = []  # oldest first
        self._numbers: dict[str, int] = {}  # the last run number of each name, for the core's life
        self._scopes: ScopePath = ()

    # --- Activities -------------------------------------------------------------------

    def running(self, activity: Activity | None = None) -> Sequence[RunInfo]:
        return [r.info for r in reversed(self._runs) if activity is None or r.info.activity == activity]

    def registered(self) -> Sequence[Activity]:
        return [r.activity for r in self._registered.values()]

    def provenance(self, activity: Activity) -> Provenance | None:
        r = self._registered.get(activity.name)
        return Provenance(r.owner.name, r.activity.scope) if r is not None else None

    def end(self, run: str) -> None:
        found = next((r for r in self._runs if r.info.id == run), None)
        if found is None:
            raise KeyError(run)
        found.registrar.close()

    # --- for the core -------------------------------------------------------------------

    def scopes(self) -> ScopePath:
        """The running Activities' Scopes, newest started first, once each."""
        return self._scopes

    def is_running(self, activity: Activity) -> bool:
        return activity.scope in self._scopes

    def register(self, activity: Activity, owner: Owner) -> None:
        """``PluginApi.register_activity``."""
        if not isinstance(activity, Activity):
            raise TypeError(f"expected an Activity, not {type(activity).__name__}")
        current = self._registered.get(activity.name)
        if current is not None:
            if current.owner.plugin != owner.plugin:
                raise ValueError(f"Activity {activity.name!r} is registered by {current.owner.name}")
            current.activity = activity
            return
        entry = _Registered(activity, owner)
        self._registered[activity.name] = entry

        def release() -> None:
            if self._registered.get(activity.name) is entry:
                del self._registered[activity.name]

        self.core.scopes.own(owner, GLOBAL, release)

    def begin(self, activity: Activity, owner: Owner) -> ActivityRunImpl:
        """``PluginApi.begin``: a run owned by ``owner``, the registering Plugin."""
        if not isinstance(activity, Activity):
            raise TypeError(f"expected an Activity, not {type(activity).__name__}")
        r = self._registered.get(activity.name)
        if r is None:
            raise ValueError(f"Activity {activity.name!r} isn't registered")
        if r.owner.plugin != owner.plugin:
            raise PermissionError(f"Activity {activity.name!r} is {r.owner.name}'s: only it begins runs of it")
        activity = r.activity
        n = self._numbers.get(activity.name, 0) + 1
        self._numbers[activity.name] = n
        who = actor()
        with self.core.tracer.span("activity.begin", owner=owner.name, activity=Label(activity.name)):
            child = owner.child(f"{activity.name}-{n}")
            registrar = ActivityRunImpl(self.core, child, activity)
            scope = (activity.scope, GLOBAL)
            info = RunInfo(activity, f"{activity.name}#{n}", child.name,
                           who.name if who is not None else "user", who.label if who is not None else None, None)
            run = _Run(registrar, info)
            registrar.run = run
            self._runs.append(run)
            self._changed()

            def ended() -> None:
                if run in self._runs:
                    self._runs.remove(run)
                    self._changed()
                if self.core.closed:
                    return
                # A closed run's span is ``close``'s, around its whole cleanup.
                timed = (self.core.tracer.span("activity.end", owner=child.name, activity=Label(activity.name))
                         if run.reason is EndReason.OWNER_GONE else nullcontext())
                with timed:
                    self.core.publish(ActivityEnded(scope=scope, activity=activity, run=info.id, reason=run.reason))

            child.track(ended)
            started = self.core.publish(ActivityStarted(scope=scope, activity=activity, run=info.id))
            run.info = info = RunInfo(activity, info.id, info.owner, info.actor, info.actor_label, started)
        return registrar

    def _changed(self) -> None:
        seen: dict[ScopeRef, None] = {}
        for r in reversed(self._runs):
            seen.setdefault(r.info.activity.scope, None)
        self._scopes = tuple(seen)
        self.core.invalidate()
