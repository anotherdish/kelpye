"""Activities: something long-lived the user is doing that isn't tied to
one View, such as a guided walkthrough or stepping through results
(CONTEXT.md).

An Activity is a module-level value in the owning Plugin's ``interfaces``
module, registered by that Plugin (``PluginApi.register_activity``); only
that Plugin begins runs of it (``PluginApi.begin``). While at least one run
is live, the Activity's Scope is in every View's Scope path, after the
Buffer Types and before GLOBAL, the newest started Activity first. So the
Keymaps, Services, Providers and View decorators contributed at it apply
wherever focus is, and a Buffer Type's keys (a prompt's, a terminal's)
still beat them. ``Buffer.scope_path`` never holds it.

Anything may be contributed at an Activity's Scope before it is registered
or running (``Registrar.in_scope(activity)``): it waits until a run is live, so
a Plugin's keys offered at an Activity (``KeyOffer(scope=activity)``) are bound ahead of time.
Settings aren't set at an Activity's Scope.

A run is a sub-owner (``ChildRegistrar``) at the Activity's Scope: what it
provides, binds or creates (Services, Decoration Layers, Buffers, Floating
Views, tasks) goes away when the run closes, when its Plugin goes away and
on a Reload. Runs of one Activity stack: the newest run's Service answers,
and the older one's is back when it closes.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar, Protocol, final

from kelpye.interfaces.config.scope import Provenance, Scope
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.ui.keymap import MAX_LABEL, check_text

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
MAX_ACTIVITY_NAME = 32
"""Characters in an Activity's name."""


@final
@dataclass(frozen=True, slots=True)
class Activity(Scope):
    """An Activity. ``label`` is drawn in the mode line while it runs;
    ``doc`` is shown by ``activities-show``.

    An Activity is its name: values with the same name are equal and hash
    alike, whatever their label or doc, so the value a Reload imports
    matches the registered one.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or
    is longer than ``MAX_ACTIVITY_NAME``, or a label that is empty, longer
    than ``keymap.MAX_LABEL`` or has control characters.
    """

    kind: ClassVar[str] = "activity"
    name: str
    label: str = field(compare=False)
    doc: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_ACTIVITY_NAME or not _NAME.fullmatch(self.name):
            raise ValueError(f"invalid Activity name: {self.name!r:.40}")
        try:
            check_text(self.label, MAX_LABEL)
        except ValueError as e:
            raise ValueError(f"invalid Activity label {self.label!r:.40}: {e}") from None

    @property
    def key(self) -> str:
        return self.name

    def __str__(self) -> str:
        return f"activity {self.name}"


class EndReason(StrEnum):
    """Why a run ended (``ActivityEnded``)."""

    CLOSED = "closed"
    """``ActivityRun.close`` or ``Activities.end``."""
    OWNER_GONE = "owner-gone"
    """Its Plugin was disabled or reloaded, or its owner closed."""


@dataclass(frozen=True, slots=True)
class RunInfo:
    """One live run, for displays and agents.

    ``id`` is ``"{activity.name}#{n}"``, unique for the core's life.
    ``owner`` is the run's owner name; ``actor`` the actor that began it
    (``"user"`` for the user's input) and ``actor_label`` that actor's
    Owner Label, if it has one. ``started`` is its ``ActivityStarted``,
    whose cause is the Command run that began it; None if the Event wasn't
    published (begun while a secret prompt's input was handled).
    """

    activity: Activity
    id: str
    owner: str
    actor: str
    actor_label: str | None
    started: EventId | None


class ActivityRun(ChildRegistrar, Protocol):
    """One run of an Activity (``PluginApi.begin``): a sub-owner whose
    ``scope`` is the Activity's. ``close`` ends it.
    """

    @property
    def info(self) -> RunInfo: ...


class Activities(Protocol):
    def running(self, activity: Activity | None = None) -> Sequence[RunInfo]:
        """Live runs, of ``activity`` only if given, newest first."""
        ...

    def registered(self) -> Sequence[Activity]:
        """Every registered Activity, in registration order."""
        ...

    def provenance(self, activity: Activity) -> Provenance | None:
        """Who registered ``activity``; None if no Plugin has."""
        ...

    def end(self, run: str) -> None:
        """Close the live run with this ``RunInfo.id``, as its owner's
        ``close`` would (``EndReason.CLOSED``). Raises KeyError if no live run
        has it. For ``activity-stop``; the owner ends its own runs with
        ``ActivityRun.close``.
        """
        ...
