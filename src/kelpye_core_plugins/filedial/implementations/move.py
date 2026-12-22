"""Moving a file and its Buffer: ``plan`` looks and changes nothing,
``carry_out`` moves it and then updates the files that import it.

The file moves before the imports change, so a move that fails leaves
everything as it was. A failure after it is reported, never undone.
"""

from __future__ import annotations

import dataclasses
import errno
import posixpath
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, FileStat, Host
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Miss
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.filedial.interfaces import SERVER_SECONDS
from kelpye_core_plugins.lang.interfaces.edits import (
    EditOutcome,
    TextFileEdit,
    WorkspaceEdit,
    WorkspaceEdits,
    provider_root,
)
from kelpye_core_plugins.lang.interfaces.requests import FileMoveEdits, ProviderGaps


@dataclass(frozen=True, slots=True)
class ImportEdit:
    """One language server's edits, confined to ``root``."""

    server: str
    root: Location
    edits: tuple[TextFileEdit, ...]


@dataclass(frozen=True, slots=True)
class Plan:
    """``replaces``: the file at ``target`` a move would overwrite.
    ``missing``: ``target``'s directory doesn't exist. ``trouble``: why some
    imports can't be updated. ``read``: the files the edits are against that
    aren't open, as they were."""

    source: Location
    target: Location
    replaces: FileStat | None = None
    missing: bool = False
    imports: tuple[ImportEdit, ...] = ()
    trouble: tuple[str, ...] = ()
    read: Mapping[Location, FileStat] = dataclasses.field(default_factory=dict)

    @property
    def files(self) -> tuple[Location, ...]:
        return tuple(dict.fromkeys(e.location for i in self.imports for e in i.edits))


@dataclass(frozen=True, slots=True)
class Moved:
    """``updated``: the files whose imports changed; ``problem``: why others
    that should have didn't."""

    target: Location
    updated: tuple[Location, ...] = ()
    problem: str | None = None


def shown(path: PurePosixPath) -> str:
    """``path`` on one line, whatever its name holds."""
    text = str(path)
    return text if text.isprintable() else ascii(text)


async def _stat(host: Host, path: PurePosixPath) -> FileStat | None:
    try:
        return await host.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


class Mover:
    def __init__(self, api: PluginApi) -> None:
        self._api = api

    # --- planning ---------------------------------------------------------------------------

    async def plan(self, buffer: Buffer, text: str, *, imports: bool = True) -> Plan | None:
        """What moving ``buffer``'s file to the path ``text`` takes; None if it
        is there already. ``text`` may start with ``~`` or be relative to the
        file's directory; a directory, or a path ending in ``/``, keeps the
        file's name. Raises ValueError for a move that can't be made."""
        source = buffer.location
        assert source is not None
        host = await self._api.host(source.host)
        path = await self._target(host, source.path, text)
        if path == source.path:
            return None
        target = Location(source.host, path)
        replaces, missing = await self._destination(host, path)
        on_disk = await _stat_link(host, source.path) is not None
        if replaces is not None:
            if replaces.kind is FileKind.DIRECTORY:
                raise ValueError(f"{shown(path)} is a directory")
            if not on_disk:
                raise ValueError(f"{shown(path)} exists, and this file was never saved")
        if (other := self._api.buffers.find(target)) is not None and other is not buffer:
            if other.modified:
                raise ValueError(f"{shown(path)} is open with unsaved changes")
            if replaces is None:
                raise ValueError(f"{shown(path)} is open in another Buffer")
        plan = Plan(source, target, replaces, missing)
        return await self._with_imports(host, buffer, plan) if imports and on_disk else plan

    async def _target(self, host: Host, source: PurePosixPath, text: str) -> PurePosixPath:
        if not text.strip():
            raise ValueError("no path to move to")
        if "\n" in text or "\0" in text:
            raise ValueError("a path is one line")
        if text == "~" or text.startswith("~/"):
            text = str(host.home) + text[1:]
        path = PurePosixPath("/" + posixpath.normpath(posixpath.join(source.parent, text)).lstrip("/"))
        if path == source:
            return path
        stat = await _stat(host, path)
        if text.endswith("/") or (stat is not None and stat.kind is FileKind.DIRECTORY):
            if stat is not None and stat.kind is not FileKind.DIRECTORY:
                raise ValueError(f"{shown(path)} isn't a directory")
            return path / source.name
        return path

    async def _destination(self, host: Host, path: PurePosixPath) -> tuple[FileStat | None, bool]:
        """What is at ``path``, a dangling symlink included, and whether its
        directory is missing."""
        above = path.parent
        while (stat := await _stat(host, above)) is None:
            above = above.parent
        if stat.kind is not FileKind.DIRECTORY:
            raise ValueError(f"{shown(above)} isn't a directory")
        if above != path.parent:
            return None, True
        return await _stat_link(host, path), False

    async def _with_imports(self, host: Host, buffer: Buffer, plan: Plan) -> Plan:
        """``plan`` with what the language servers say changes. Where two
        would edit one file, the better ranked does."""
        async with self._api.ask(FileMoveEdits(source=plan.source, target=plan.target), at=buffer,
                                 timeout=SERVER_SECONDS) as asking:
            answers = await asking.collect()
            trouble = [f"{p.name} {'took too long' if miss is Miss.TIMEOUT else 'failed'}"
                       for p, miss in asking.misses.items() if miss is not Miss.NONE]
        async with self._api.ask(ProviderGaps(buffer=buffer, request=FileMoveEdits)) as gaps:
            trouble += [f"{g.provider} {g.reason}" for a in await gaps.collect() for g in a.value if g.starting]
        found: list[ImportEdit] = []
        claimed: set[Location] = set()
        for answer in answers:
            name, ops = answer.provider.name, answer.value.operations
            edits = tuple(op for op in ops if isinstance(op, TextFileEdit) and op.location not in claimed)
            if any(not isinstance(op, TextFileEdit) for op in ops):
                trouble.append(f"{name} wants to change more than text")
            elif edits:
                root = provider_root(answer.provider, buffer)
                refusal = await self._api.service(WorkspaceEdits).refusal(WorkspaceEdit(edits), root=root)
                if refusal is not None:
                    trouble.append(f"{name}'s changes can't be made: {refusal}")
                    continue
                found.append(ImportEdit(name, root, edits))
                claimed |= {e.location for e in edits}
        read = {loc: await host.stat(loc.path) for loc in claimed if self._api.buffers.find(loc) is None}
        return dataclasses.replace(plan, imports=tuple(found), trouble=tuple(trouble), read=read)

    # --- carrying it out --------------------------------------------------------------------

    async def carry_out(self, buffer: Buffer, plan: Plan, *, imports: bool) -> Moved:
        """Make the move, and with ``imports`` the edits. Raises, with nothing
        moved, if anything looked at has changed since ``plan``."""
        with self._api.span("filedial.move", files=len(plan.files) if imports else 0) as span:
            host = await self._api.host(plan.source.host)
            await self._recheck(host, buffer, plan, imports)
            if plan.missing:
                await host.mkdir(plan.target.path.parent, mode=None)
            try:
                await self._api.buffers.move(plan.source, plan.target, overwrite=plan.replaces is not None)
            except OSError as e:
                if e.errno == errno.EXDEV:
                    raise ValueError(f"{shown(plan.target.path)} is on another filesystem") from e
                raise
            updated, problems = await self._update(plan) if imports else ([], [])
            span.set("updated", len(updated))
        return Moved(plan.target, tuple(updated), "; ".join(problems) or None)

    async def _recheck(self, host: Host, buffer: Buffer, plan: Plan, imports: bool) -> None:
        if buffer.location != plan.source:
            raise ValueError(f"{buffer.name} moved meanwhile")
        if plan.replaces is not None and await _stat_link(host, plan.target.path) != plan.replaces:
            raise ValueError(f"{shown(plan.target.path)} changed meanwhile")
        if not imports:
            return
        for loc, stat in plan.read.items():
            if self._api.buffers.find(loc) is None and await _stat(host, loc.path) != stat:
                raise ValueError(f"{shown(loc.path)} changed meanwhile")
        for i in plan.imports:
            why = await self._api.service(WorkspaceEdits).refusal(WorkspaceEdit(i.edits), root=i.root)
            if why is not None:
                raise ValueError(why)

    async def _update(self, plan: Plan) -> tuple[list[Location], list[str]]:
        """Apply the edits, the moved file's at its new place. Files they
        open are saved and closed again."""
        buffers = self._api.buffers
        updated: list[Location] = []
        problems: list[str] = []
        for i in plan.imports:
            edits = [dataclasses.replace(e, location=plan.target) if e.location == plan.source else e for e in i.edits]
            inside = tuple(e for e in edits if e.location.is_within(i.root))
            if len(inside) < len(edits):
                problems.append(f"{shown(plan.target.path)} is outside what {i.server} may change")
            if not inside:
                continue
            closed = [e.location for e in inside if buffers.find(e.location) is None]
            report = await self._api.service(WorkspaceEdits).apply(
                WorkspaceEdit(inside), root=i.root, title=f"imports [{i.server}]", confirm_in=None)
            updated += [op.location for op in report.done if isinstance(op, TextFileEdit)]
            if report.outcome is not EditOutcome.APPLIED:
                problems.append(report.reason or report.outcome.value)
            for loc in closed:
                b = buffers.find(loc)
                if b is not None and not b.modified and not self._shown(b):
                    buffers.close(b)
        return list(dict.fromkeys(updated)), problems

    def _shown(self, buffer: Buffer) -> bool:
        return any(v.buffer is buffer for c in self._api.clients() for v in c.layout.views())


async def _stat_link(host: Host, path: PurePosixPath) -> FileStat | None:
    """``path``'s own entry: a symlink's, not its target's, so a dangling one
    is there too."""
    try:
        entries = await host.list_dir(path.parent)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return next((e.stat for e in entries if e.name == path.name), None)
