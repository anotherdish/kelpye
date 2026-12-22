"""Workspace Edits: text and file changes across many files, applied as
one checked, confirmed unit (CONTEXT.md). ``lang`` provides the
``WorkspaceEdits`` Service at GLOBAL; Providers apply their edits through it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

from kelpye.interfaces.config.scope import ScopeKind
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import PositionEncoding, TextEdit
from kelpye.interfaces.ui.view import View


class IfExists(StrEnum):
    """What a create or rename does when its target exists."""

    FAIL = "fail"
    OVERWRITE = "overwrite"  # counts as a delete of the target
    SKIP = "skip"


@dataclass(frozen=True, slots=True, kw_only=True)
class TextFileEdit:
    """One batch of ``edits`` (``TextEdit``'s batch rules) to ``location``.

    ``version`` is the open Buffer's ``version`` the edits were made
    against; None makes no claim. An open Buffer at another version makes
    the whole Workspace Edit refused. Without an open Buffer, ranges are
    against the file on disk. The edits' columns count ``units``.
    """

    location: Location
    version: int | None
    edits: tuple[TextEdit, ...]
    units: PositionEncoding = PositionEncoding.UTF32


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateFile:
    location: Location
    exists: IfExists = IfExists.FAIL


@dataclass(frozen=True, slots=True, kw_only=True)
class RenameFile:
    """Move ``source`` (a file or directory) to ``target``. Open Buffers
    under ``source`` move with it, their unsaved changes kept.
    """

    source: Location
    target: Location
    exists: IfExists = IfExists.FAIL

    def __post_init__(self) -> None:
        if self.source == self.target:
            raise ValueError(f"rename of {self.source} to itself")


@dataclass(frozen=True, slots=True, kw_only=True)
class DeleteFile:
    """Delete ``location``; a directory needs ``recursive``. Open Buffers
    under it are closed.
    """

    location: Location
    recursive: bool = False
    ignore_if_missing: bool = False


type FileOperation = TextFileEdit | CreateFile | RenameFile | DeleteFile


@dataclass(frozen=True, slots=True)
class WorkspaceEdit:
    """``operations``, applied in order. Never empty."""

    operations: tuple[FileOperation, ...]

    def __post_init__(self) -> None:
        if not self.operations:
            raise ValueError("a WorkspaceEdit needs at least one operation")


class EditOutcome(StrEnum):
    APPLIED = "applied"  # every operation
    REFUSED = "refused"  # none: a check failed or the user said no
    ABORTED = "aborted"  # stopped at ``failed``; ``done`` stay applied


@dataclass(frozen=True, slots=True, kw_only=True)
class EditReport:
    """What ``WorkspaceEdits.apply`` did. ``done``: the operations applied,
    in order. ``failed``: the one that stopped it (ABORTED), or the one a
    check refused (REFUSED, if one did). ``reason``: why it isn't APPLIED.
    ``saved``: files that weren't open, so were opened, edited and saved.
    """

    outcome: EditOutcome
    done: tuple[FileOperation, ...] = ()
    failed: FileOperation | None = None
    reason: str | None = None
    saved: tuple[Location, ...] = ()

    def __post_init__(self) -> None:
        if self.outcome is EditOutcome.APPLIED:
            ok = self.failed is None and self.reason is None
        elif self.outcome is EditOutcome.REFUSED:
            ok = not self.done and not self.saved and self.reason is not None
        else:
            ok = self.failed is not None and self.reason is not None
        if not ok:
            raise ValueError(f"inconsistent {self.outcome} report")


class WorkspaceEdits(ABC):
    """The Service that applies Workspace Edits."""

    @abstractmethod
    async def apply(self, edit: WorkspaceEdit, *, root: Location, title: str,
                    confirm_in: View | None) -> EditReport:
        """Apply ``edit`` for the actor, never raising for an operation's
        failure.

        1. Check every operation first; any failure is REFUSED with nothing
           changed: a Location outside ``root`` or on another Host, or
           that leads outside it through a symlink (checked again before
           each operation runs, which is ABORTED if it now does); a
           ``TextFileEdit`` whose ``version`` isn't its open Buffer's; a
           delete, or an overwrite, of a file with an open modified Buffer.
        2. If it deletes or overwrites anything, ask once, listing every
           such path: a confirm only the user can answer (``USER``) in
           ``confirm_in``'s Client, titled ``title``. No View, an
           unattended run, a cancel or a no is REFUSED.
        3. Apply in order. The first failure is ABORTED; what was done
           stays (no rollback).

        Each Buffer edited gets one Edit Group, joining the calling
        Command run's. A file with no open Buffer is opened, edited and
        saved, and stays open. Events it causes chain to the calling run.
        Ends with a notification listing the files: INFO when APPLIED,
        WARNING otherwise.
        """

    @abstractmethod
    async def refusal(self, edit: WorkspaceEdit, *, root: Location) -> str | None:
        """Why ``apply`` would refuse ``edit`` now (its step 1), changing and
        asking nothing; None if it wouldn't."""


def provider_root(provider: ProviderRef, buffer: Buffer) -> Location:
    """The ``root`` a Provider's edits for ``buffer`` are confined to: the
    directory the Provider was registered at, else ``buffer``'s Workspace
    root, else ``buffer.directory``.
    """
    scope = provider.provenance.scope
    if scope is not None and scope.kind is ScopeKind.DIRECTORY:
        return Location.parse(scope.key)
    return buffer.containing_workspace.root if buffer.containing_workspace is not None else buffer.directory
