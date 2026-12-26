"""Requirements: what a Plugin needs on this machine (CONTEXT.md).

A Plugin says what it needs (``Plugin.requirements``); the core reconciles
that with what is installed, in the background: after each load and whenever
a GLOBAL Setting changes. Startup and Reload never wait for it.

What the core does with each kind:

- ``Program``: looked up on PATH, never installed.
- ``NpmPackage``: kept at its latest version in the core's state directory.
  Without a state directory it is never ready.

Consent. Only the user approves (``requirements-review``); an Agent Session
is refused whatever its Agent Permissions allow.

- An approval names one ``PackageTree``, dependencies included: exactly
  that tree is installed, from the npm registry, with no install scripts run.
- A package's first install always asks. After that ``plugins.updates``
  decides: ``ASK`` asks for each new version, ``AUTO`` takes a newer version
  once every package in its tree is at least ``AUTO_MIN_AGE`` old. New
  versions are looked for after each load.
- A denial is remembered: of the package when none is installed, else of
  that one version. The user can approve it later from the same list.

An update never takes away what works: until a new tree is in place, and if
it fails or is denied, the installed one stays ready. A running process
keeps the tree it was started with. A package no Plugin has wanted for
``KEEP_UNWANTED`` is removed once nothing runs from it.

Not defended: an approved package runs with the user's full rights and may
itself download more, and any process of the user's can edit the state
directory. Directory Config can't add, approve or change a Requirement.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Protocol

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import Event

AUTO_MIN_AGE = timedelta(days=7)
KEEP_UNWANTED = timedelta(days=7)

_NPM_NAME = re.compile(r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*")
_PROGRAM = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*")


class UpdatePolicy(StrEnum):
    """``plugins.updates``."""

    ASK = "ask"
    AUTO = "auto"


@dataclass(frozen=True, slots=True)
class NpmPackage:
    """The npm registry package ``name``, run through its command ``bin``.
    ``reason`` tells the user what it is for, and isn't part of its identity.

    Raises ValueError unless ``name`` is a plain registry name (no version,
    URL or path) and ``bin`` a bare command name.
    """

    name: str
    bin: str
    reason: str = field(compare=False)

    def __post_init__(self) -> None:
        if len(self.name) > 214 or not _NPM_NAME.fullmatch(self.name):
            raise ValueError(f"not an npm package name: {self.name!r:.80}")
        if not _PROGRAM.fullmatch(self.bin):
            raise ValueError(f"not a command name: {self.bin!r:.80}")


@dataclass(frozen=True, slots=True)
class Program:
    """A program on the local Host's PATH. Raises ValueError unless ``name``
    is a bare file name."""

    name: str
    reason: str = field(compare=False)

    def __post_init__(self) -> None:
        if not _PROGRAM.fullmatch(self.name):
            raise ValueError(f"not a program name: {self.name!r:.80}")


type Requirement = NpmPackage | Program


@dataclass(frozen=True, slots=True)
class LockedPackage:
    """One package of a tree. ``integrity`` is the registry's hash of its contents."""

    name: str
    version: str
    integrity: str


@dataclass(frozen=True, slots=True)
class PackageTree:
    """A package at one version with every dependency resolved. Equal
    ``digest`` means the same packages with the same contents."""

    digest: str
    version: str
    packages: tuple[LockedPackage, ...]


class RequirementPhase(StrEnum):
    """What the core is doing about a Requirement, or why it stopped."""

    IDLE = "idle"  # nothing to do
    CHECKING = "checking"  # looking for the latest version
    AWAITING_APPROVAL = "awaiting-approval"
    INSTALLING = "installing"
    DENIED = "denied"
    MISSING = "missing"  # a Program that isn't on PATH
    FAILED = "failed"  # tried again after the next load, as when offline


@dataclass(frozen=True, slots=True)
class Want:
    """``plugin`` declared the Requirement, for ``reason``."""

    plugin: str
    reason: str


@dataclass(frozen=True, slots=True)
class RequirementStatus:
    """``ready``: it can be used now, whatever ``phase`` says of an update.
    ``candidate`` is the tree being offered, installed or denied; it and
    ``installed`` are None for a Program. ``detail`` explains ``phase`` to
    the user."""

    requirement: Requirement
    wanted_by: tuple[Want, ...]
    ready: bool
    phase: RequirementPhase
    installed: PackageTree | None = None
    candidate: PackageTree | None = None
    detail: str = ""


class RequirementNotReady(LookupError):
    """``status`` is None for a Requirement no Plugin declares now."""

    def __init__(self, requirement: Requirement, status: RequirementStatus | None) -> None:
        why = status.detail or status.phase.value if status is not None else "no enabled Plugin requires it"
        super().__init__(f"{requirement.name}: {why}")
        self.requirement = requirement
        self.status = status


class Requirements(Protocol):
    def status(self) -> Sequence[RequirementStatus]:
        """Every Requirement enabled Plugins declare now, in declaration order."""
        ...

    def command(self, requirement: Requirement, *args: str) -> tuple[str, ...]:
        """The argv that runs ``requirement`` with ``args``, its first item an
        absolute path. It runs what is installed when the process starts, so
        ask again for each launch. Raises RequirementNotReady."""
        ...


class GlobalSettings(Protocol):
    def get[T](self, setting: Setting[T]) -> T:
        """The GLOBAL value. Raises ValueError unless ``setting`` is read only
        globally, so no directory's config decides what is installed."""
        ...


@dataclass(frozen=True, kw_only=True)
class RequirementChanged(Event):
    """A Requirement's status changed. ``status`` is None once no Plugin
    declares it. ``scope`` is ``GLOBAL_PATH``."""

    requirement: Requirement
    status: RequirementStatus | None
