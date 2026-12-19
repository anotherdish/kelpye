"""``WorkspaceEdits`` (lang/interfaces/edits.py)."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import Host, WriteConflict
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.command import Unattended
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer, BufferId, Buffers
from kelpye.interfaces.text.text import PositionEncoding, Range, Text, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, PromptCancelled
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.edits import (
    CreateFile,
    DeleteFile,
    EditOutcome,
    EditReport,
    FileOperation,
    IfExists,
    RenameFile,
    TextFileEdit,
    WorkspaceEdit,
    WorkspaceEdits,
)

MAX_LISTED = 20  # files named in a prompt or notification; the rest are counted


class _Refused(Exception):
    """A check failed: nothing is changed."""

    def __init__(self, reason: str, op: FileOperation | None = None) -> None:
        super().__init__(reason)
        self.op = op


class _Failed(Exception):
    """An operation can't be done safely now; the edit stops here."""


def shown(location: Location) -> str:
    return str(location.path) if location.host == LOCAL else f"{location.host}:{location.path}"


def listing(locations: Sequence[Location]) -> str:
    names = list(dict.fromkeys(shown(loc) for loc in locations))
    more = len(names) - MAX_LISTED
    return ", ".join(names[:MAX_LISTED]) + (f" and {more} more" if more > 0 else "")


def locations(op: FileOperation) -> tuple[Location, ...]:
    match op:
        case RenameFile():
            return (op.source, op.target)
        case TextFileEdit() | CreateFile() | DeleteFile():
            return (op.location,)


def open_under(buffers: Buffers, loc: Location) -> list[Buffer]:
    """Open Buffers at ``loc`` or under it, unlisted ones too."""
    return [b for b in buffers.all(unlisted=True) if b.location is not None and b.location.is_within(loc)]


async def escapes(host: Host, real_root: PurePosixPath, op: FileOperation) -> Location | None:
    """The first of ``op``'s Locations that, symlinks resolved, isn't
    strictly inside ``real_root``. A write follows a final symlink, so
    its whole path is resolved; a rename or delete acts on the entry
    itself, so only its parent is."""
    follows = isinstance(op, TextFileEdit | CreateFile)
    for loc in locations(op):
        path = loc.path
        real = await host.realpath(path) if follows else await host.realpath(path.parent) / path.name
        if real == real_root or not real.is_relative_to(real_root):
            return loc
    return None


def in_code_points(text: Text, op: TextFileEdit) -> tuple[TextEdit, ...]:
    """``op``'s edits with their columns counted in code points of ``text``."""
    if op.units is PositionEncoding.UTF32:
        return op.edits
    ends = text.from_units([(p.line, p.col) for e in op.edits for p in (e.range.start, e.range.end)], op.units)
    return tuple(TextEdit(Range(ends[2 * i], ends[2 * i + 1]), e.text) for i, e in enumerate(op.edits))


def one_line(text: str) -> str:
    return " ".join(text.split())


class Edits(WorkspaceEdits):
    def __init__(self, api: PluginApi) -> None:
        self.api = api

    async def apply(self, edit: WorkspaceEdit, *, root: Location, title: str,
                    confirm_in: View | None) -> EditReport:
        title = one_line(title)
        with self.api.span("lang.workspace-edit", operations=len(edit.operations)) as span:
            try:
                host, real_root, overwrites = await self._check(edit, root)
                await self._confirm(overwrites, edit, title, confirm_in)
            except _Refused as e:
                report = EditReport(outcome=EditOutcome.REFUSED, failed=e.op, reason=str(e))
            else:
                report = await self._run(edit, set(overwrites), host, real_root)
            span.set("outcome", Label(report.outcome.value))
            span.set("done", len(report.done))
        self._notify(edit, report, title)
        return report

    # --- 1. checks -------------------------------------------------------------------------

    async def _check(self, edit: WorkspaceEdit, root: Location
                     ) -> tuple[Host, PurePosixPath, dict[int, Location]]:
        """Refuse what may not be done at all. Returns ``root``'s Host, its
        resolved path, and the operations (by index) that overwrite an
        existing file, with that file: only those may overwrite, once confirmed."""
        for op in edit.operations:
            for loc in locations(op):
                if loc == root or not loc.is_within(root):  # by host and path components
                    raise _Refused(f"{shown(loc)} is outside {shown(root)}", op)
        try:
            host = await self.api.host(root.host)
            real_root = await host.realpath(root.path)
        except Exception as e:
            raise _Refused(f"can't reach {shown(root)}: {e}") from e
        for op in edit.operations:
            try:
                outside = await escapes(host, real_root, op)
            except Exception as e:
                raise _Refused(f"can't resolve {listing(locations(op))}: {e}", op) from e
            if outside is not None:
                raise _Refused(f"{shown(outside)} leads outside {shown(root)} through a symlink", op)
        overwrites: dict[int, Location] = {}
        for i, op in enumerate(edit.operations):
            match op:
                case TextFileEdit(location=loc, version=version):
                    b = self.api.buffers.find(loc)
                    if version is not None and b is not None and b.version != version:
                        raise _Refused(f"{shown(loc)} has changed since the edit was made", op)
                case DeleteFile(location=loc):
                    self._refuse_modified(loc, op)
                case CreateFile(location=loc, exists=IfExists.OVERWRITE) | RenameFile(
                        target=loc, exists=IfExists.OVERWRITE):
                    self._refuse_modified(loc, op)
                    if await _exists(host, loc):
                        overwrites[i] = loc
                case _:
                    pass
        return host, real_root, overwrites

    def _refuse_modified(self, loc: Location, op: FileOperation) -> None:
        for b in open_under(self.api.buffers, loc):
            if b.modified:
                raise _Refused(f"{b.name} has unsaved changes", op)

    # --- 2. one confirmation ----------------------------------------------------------------

    async def _confirm(self, overwrites: dict[int, Location], edit: WorkspaceEdit, title: str,
                       confirm_in: View | None) -> None:
        deletes = [op.location for op in edit.operations if isinstance(op, DeleteFile)]
        if not deletes and not overwrites:
            return
        client = self.api.client_for(confirm_in) if confirm_in is not None else None
        if client is None:
            raise _Refused("deleting or overwriting files needs the user's confirmation, and there is no one to ask")
        parts = [f"delete {listing(deletes)}" if deletes else "", f"overwrite {listing(list(overwrites.values()))}"
                 if overwrites else ""]
        label = f"{title}: {'; '.join(p for p in parts if p)}? "
        try:
            yes = await client.prompt.confirm(label, answerer=USER)
        except PromptCancelled:
            yes = False
        except (Unattended, RuntimeError) as e:  # an unattended run, or another prompt is active
            raise _Refused(f"couldn't ask to confirm: {e}") from e
        if not yes:
            raise _Refused("not confirmed")

    # --- 3. operations in order -----------------------------------------------------------

    async def _run(self, edit: WorkspaceEdit, overwrites: set[int], host: Host,
                   real_root: PurePosixPath) -> EditReport:
        done: list[FileOperation] = []
        run = _Run(self.api, host, real_root)
        with run.groups:
            for i, op in enumerate(edit.operations):
                try:
                    await run.do(op, i in overwrites)
                except Exception as e:  # noqa: BLE001 - an operation's failure is reported, never raised
                    reason = f"{type(op).__name__} {listing(locations(op))}: {str(e) or type(e).__name__}"
                    return EditReport(outcome=EditOutcome.ABORTED, done=tuple(done), failed=op, reason=reason,
                                      saved=tuple(dict.fromkeys(run.saved)))
                done.append(op)
        return EditReport(outcome=EditOutcome.APPLIED, done=tuple(done), saved=tuple(dict.fromkeys(run.saved)))

    # --- reporting --------------------------------------------------------------------------

    def _notify(self, edit: WorkspaceEdit, report: EditReport, title: str) -> None:
        files = [loc for op in edit.operations for loc in locations(op)]
        if report.outcome is EditOutcome.APPLIED:
            self.api.notifications.notify(f"Changed {listing(files)}", Level.INFO, title=title or None)
        else:
            self.api.notifications.notify(f"{report.outcome.value}: {report.reason}. Files: {listing(files)}",
                                          Level.WARNING, title=title or None)


class _Run:
    """The state of applying one Workspace Edit's operations."""

    def __init__(self, api: PluginApi, host: Host, real_root: PurePosixPath) -> None:
        self.api, self.host, self.real_root = api, host, real_root
        self.groups = ExitStack()  # one Edit Group per Buffer, joining an enclosing one (a Command run's)
        self.saved: list[Location] = []
        self.touched: set[BufferId] = set()
        self.opened: set[BufferId] = set()

    async def do(self, op: FileOperation, overwrite: bool) -> None:
        outside = await escapes(self.host, self.real_root, op)  # again: a symlink may have appeared since
        if outside is not None:
            raise _Failed(f"{shown(outside)} now leads outside the root through a symlink")
        match op:
            case TextFileEdit():
                await self.text(op)
            case CreateFile():
                await self.create(op, overwrite)
            case RenameFile():
                await self.rename(op, overwrite)
            case DeleteFile():
                await self.delete(op)

    async def text(self, op: TextFileEdit) -> None:
        buffers = self.api.buffers
        b = buffers.find(op.location)
        if b is None:
            b = await buffers.open(op.location, create=False)  # never creates a file
            self.opened.add(b.id)
        elif op.version is not None and b.id not in self.touched and b.version != op.version:
            raise _Failed("changed since the edit was checked")
        if b.id not in self.touched:
            self.groups.enter_context(b.group())
            self.touched.add(b.id)
        b.apply(in_code_points(b.text, op))
        if b.id in self.opened:
            await buffers.save(b)
            assert b.location is not None
            self.saved.append(b.location)

    async def create(self, op: CreateFile, overwrite: bool) -> None:
        if overwrite:
            self.close_under(op.location)
        try:  # overwrite only what the user confirmed; a file that appeared since fails
            await self.host.write(op.location.path, b"", expect=None if overwrite else "absent")
        except WriteConflict:
            if op.exists is not IfExists.SKIP:
                raise _Failed("it exists") from None

    async def rename(self, op: RenameFile, overwrite: bool) -> None:
        if overwrite:
            self.close_under(op.target)
        elif self.open_under(op.target):
            raise _Failed(f"{shown(op.target)} is open")
        moving = self.open_under(op.source)
        try:
            await self.host.rename(op.source.path, op.target.path, overwrite=overwrite)
        except FileExistsError:
            if op.exists is IfExists.SKIP:
                return
            raise
        for b in moving:
            assert b.location is not None
            to = Location(op.target.host, op.target.path / b.location.path.relative_to(op.source.path))
            await self.api.buffers.relocate(b, to)

    async def delete(self, op: DeleteFile) -> None:
        closing = self.open_under(op.location)
        self.refuse_modified(closing)
        try:
            await self.host.remove(op.location.path, recursive=op.recursive)
        except FileNotFoundError:
            if not op.ignore_if_missing:
                raise
        for b in closing:
            self.api.buffers.close(b)

    def close_under(self, loc: Location) -> None:
        """Close the Buffers a confirmed overwrite replaces; checked again,
        since they may have been edited while the user was asked."""
        buffers = self.open_under(loc)
        self.refuse_modified(buffers)
        for b in buffers:
            self.api.buffers.close(b)

    @staticmethod
    def refuse_modified(buffers: Sequence[Buffer]) -> None:
        for b in buffers:
            if b.modified:
                raise _Failed(f"{b.name} has unsaved changes")

    def open_under(self, loc: Location) -> list[Buffer]:
        return open_under(self.api.buffers, loc)


async def _exists(host: Host, loc: Location) -> bool:
    try:
        await host.stat(loc.path)
    except FileNotFoundError:
        return False
    except Exception as e:
        raise _Refused(f"can't check {shown(loc)}: {e}") from e
    return True
