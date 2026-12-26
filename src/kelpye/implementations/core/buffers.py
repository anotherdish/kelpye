"""The Buffer registry: create, open, save, close and save transforms (WP3,
text). ``UserApi.patch`` docs cite ``Buffers.save`` by this path.

Status: create/create_unowned/get/find/all/close/touch, guard_close/close_reasons, ``open`` (read,
decode, Workspace discovery and directory config files, the Buffer Type, the effective Workspace,
Activation Rules), ``set_type``, ``set_directory``, ``set_workspace`` and a basic ``save`` are
implemented, the file of every open Buffer is watched for ``FileChangedOnDisk``, and ``sync`` (and
``revert``, built on it) applies the file as a line diff (``difflib``). Full save-transform
semantics (dropping a transform's edits when the Buffer changed while it awaited) are WP3's.
"""

from __future__ import annotations

import asyncio
import difflib
import errno
import logging
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING

from kelpye.implementations.core.buffer import BufferImpl
from kelpye.implementations.core.owners import Owner, acting, actor, actor_name, run_as, running
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, Provenance
from kelpye.interfaces.hosts.host import ChangeKind, FileKind, FileStat, FsChange, Host
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace, WorkspaceBinding, WorkspaceReasonKind
from kelpye.interfaces.runtime.command import SaveTransform
from kelpye.interfaces.runtime.events import (
    BufferClosed,
    BufferCreated,
    BufferMoved,
    BufferSaved,
    BufferTypeChanged,
    BufferWorkspaceChanged,
    FileChangedOnDisk,
    FileMoved,
)
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import CLOSE_CHECK_SECONDS, Buffer, BufferId, DiskFile
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.codec import CodecInfo, Newline
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.core")

NEW_FILE_CODEC = CodecInfo("utf-8", Newline.LF)

type CloseCheck = Callable[[Buffer], Awaitable[str | None]]

_REASON_MAX = 200  # a guard's reason is one short line in a confirm


@dataclass(eq=False, slots=True)
class _Transform:
    fn: SaveTransform
    order: int
    seq: int
    owner: Owner


class Buffers:
    """Implements ``kelpye.interfaces.text.buffer.Buffers``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._ids = count(1)
        self._buffers: dict[BufferId, BufferImpl] = {}
        self._mru: list[BufferImpl] = []  # most recently shown first
        self._opening: dict[Location, asyncio.Future[BufferImpl]] = {}
        self._transforms: list[_Transform] = []
        self._transform_seq = count()
        self._guards: dict[BufferId, tuple[Owner, CloseCheck]] = {}

    # --- creating ------------------------------------------------------------------

    def _unique(self, name: str, *, besides: BufferImpl | None = None) -> str:
        taken = {b.name for b in self._buffers.values() if b is not besides}
        if name not in taken:
            return name
        n = 2
        while f"{name}<{n}>" in taken:
            n += 1
        return f"{name}<{n}>"

    def _add(self, buffer: BufferImpl, *, silent: bool = False, adopt: WorkspaceBinding | None = None) -> BufferImpl:
        self._rebind(buffer, None, adopt)  # before BufferCreated: its subscribers read it
        self._buffers[buffer.id] = buffer
        self._mru.append(buffer)
        self.core.scopes.open(buffer.scope, lambda: buffer.scope_path)
        if buffer.owner_ is not None:
            buffer.untrack_owner = buffer.owner_.track(lambda: self._close(buffer))
        if not buffer.closed and not silent:
            self.core.publish(BufferCreated(scope=buffer.scope_path, buffer=buffer.id))
            self.core.extensions.reconcile(buffer)
        return buffer

    def _new_id(self) -> BufferId:
        return BufferId(f"b{next(self._ids)}")

    def create(self, name: str, *, type: BufferType = TEXT, text: str = "", listed: bool = True,
               read_only: bool = False, directory: Location | None = None) -> BufferImpl:
        return self.create_for(running(), name, type=type, text=text, listed=listed, read_only=read_only,
                               directory=directory)

    def create_for(self, owner: Owner | None, name: str, *, type: BufferType = TEXT, text: str = "",
                   listed: bool = True, read_only: bool = False, directory: Location | None = None) -> BufferImpl:
        """``create``, for ``owner`` to own. The running owner must still be
        one that may create Buffers of ``type``."""
        if directory is not None and not isinstance(directory, Location):
            raise TypeError(f"directory takes a Location, not {directory.__class__.__name__}")
        t = self.core.buffer_types.given(type, creator=running(), creating=True)
        b = BufferImpl(self.core, self._new_id(), self._unique(name), owner=owner, text=text,
                       listed=listed, read_only=read_only, type=t, directory=directory)
        if t != TEXT:  # TEXT is the fallback: a created Buffer saved under a file name takes that file's type
            b.type_explicit = True
            b.type_provenance = Provenance(actor_name(), b.scope)
        return self._add(b)

    def create_unowned(
        self,
        name: str,
        *,
        text: str = "",
        listed: bool = True,
        read_only: bool = False,
        masked: bool = False,
        history: bool = True,
        silent: bool = False,
        type: BufferType = TEXT,
    ) -> BufferImpl:
        """A Buffer with owner None (``*scratch*``, prompt input, ``*init-error*``),
        of a core ``type``. ``silent`` skips ``BufferCreated`` and Activation Rules.
        """
        b = BufferImpl(self.core, self._new_id(), self._unique(name), owner=None, text=text, listed=listed,
                       read_only=read_only, masked=masked, history=history, type=type)
        b.type_explicit = type != TEXT
        b.type_provenance = Provenance("core", b.scope) if b.type_explicit else None
        return self._add(b, silent=silent)

    async def open(self, location: Location, *, type: BufferType | None = None,
                   force_large: bool = False, create: bool = True,
                   context: Buffer | Workspace | None = None) -> BufferImpl:
        given = self.core.buffer_types.given(type) if type is not None else None  # raises before loading
        adopt = _adoption(context)
        existing = self.find(location)
        pending = self._opening.get(location)
        if existing is None and pending is not None:
            existing = await asyncio.shield(pending)
        elif existing is not None:  # before ``adopt``: it may lie in a Workspace by now
            await self.core.workspaces.look_again(existing.directory)
            if existing.closed:
                return await self.open(location, type=type, force_large=force_large, create=create, context=context)
        if existing is not None:
            if given is not None:
                self.set_type(existing, given)
            if adopt is not None and existing.binding_ is None:
                self._announce(existing, self._rebind(existing, None, adopt))
            return existing
        future: asyncio.Future[BufferImpl] = asyncio.get_running_loop().create_future()
        self._opening[location] = future
        try:
            buffer = await self._load(location, force_large, given, create, adopt)
            future.set_result(buffer)
            return buffer
        except BaseException as e:
            future.set_exception(e)
            future.exception()  # retrieved: awaiting callers get it re-raised
            raise
        finally:
            del self._opening[location]

    async def _load(self, location: Location, force_large: bool, type: BufferType | None,
                    create: bool, adopt: WorkspaceBinding | None) -> BufferImpl:
        host = await self.core.hosts.get(location.host)
        limit = None if force_large else self.core.settings.get(core_settings.FILES_MAX_SIZE)
        try:
            data, stat = await host.read(location.path, max_bytes=limit)
        except FileNotFoundError:
            if not create:
                raise
            data, stat = None, None
        if stat is not None and stat.kind is FileKind.DIRECTORY:
            raise IsADirectoryError(str(location.path))
        await self._enter_directory(location)
        if data is None:
            text, codec, read_only = "", NEW_FILE_CODEC, False
        else:
            decoded = self.core.codec.decode(data)
            text, read_only = decoded.text, decoded.read_only
            codec = None if decoded.read_only else decoded.info
        b = BufferImpl(self.core, self._new_id(), self._unique(location.path.name or "/"), owner=None, text=text,
                       location=location, read_only=read_only, codec=codec, disk_stat=stat)
        if type is not None:  # before Activation Rules, so the chosen type's Extensions never attach
            b.type_, b.type_explicit, b.type_provenance = type, True, Provenance(actor_name(), b.scope)
        else:
            b.type_, b.type_provenance = self.core.buffer_types.choose(b)
        if data is not None:
            b.disk_text_ = b.text
        with run_as(None):
            self._add(b, adopt=adopt)
        self.watch(b)
        return b

    # --- saving ----------------------------------------------------------------------

    def add_save_transform(self, fn: SaveTransform, order: int, owner: Owner) -> None:
        t = _Transform(fn, order, next(self._transform_seq), owner)
        self._transforms.append(t)
        self.core.scopes.own(owner, GLOBAL, lambda: self._transforms.remove(t))

    async def save(self, buffer: Buffer, *, to: Location | None = None, force: bool = False) -> None:
        b = self._impl(buffer)
        if to is None and b.location is None:
            raise ValueError(f"{b.name} has no Location")
        if to is None and b.codec is None:
            raise ValueError(f"{b.name} couldn't be decoded; save it with to=")
        if to is not None:
            self._check_free(b, to)
        if b.moving:
            raise ValueError(f"{b.name} is being moved")
        with b.group():
            for t in sorted(self._transforms, key=lambda t: (t.order, t.seq)):
                with run_as(t.owner), self.core.tracer.span("save.transform", owner=t.owner.name):
                    version = b.version
                    edits = await t.fn(b)
                if edits and b.version == version:
                    b.apply(edits)
        target = to if to is not None else b.location
        assert target is not None
        host = await self.core.hosts.get(target.host)
        if b.moving:  # since the transforms began
            raise ValueError(f"{b.name} is being moved")
        data = self.core.codec.encode(str(b.text), b.codec or NEW_FILE_CODEC)
        expect = None if force or to is not None else (b.disk_stat if b.disk_stat is not None else "absent")
        b.saving = True
        try:
            b.disk_stat_ = await host.write(target.path, data, expect=expect)
        finally:
            b.saving = False
        previous_location, previous = b.location, b.directory
        adopt = _moved_from(b)
        if to is not None:
            b.codec_ = b.codec_ or NEW_FILE_CODEC
            await self._move_to(b, to)
        b.disk_text_ = b.text
        b.disk_changed_ = None
        b.mark_saved()
        if to is not None and to != previous_location:
            self._moved(b, previous_location, previous, adopt)
        self.core.publish(BufferSaved(scope=b.scope_path, buffer=b.id, location=target))

    async def move(self, source: Location, target: Location, *, overwrite: bool = False) -> None:
        if target.host != source.host:
            raise ValueError(f"{source.uri()} can't move to {target.host}: a file never changes Host")
        if target == source:
            return
        moving = self._under(source)
        replaced = [b for b in self._under(target) if b not in moving]
        for b in replaced:
            if not overwrite:
                raise ValueError(f"{b.name} is already open at {target.uri()}")
            if b.modified:
                raise ValueError(f"{b.name}, open at {target.uri()}, has unsaved changes")
        for b in (*moving, *replaced):
            if b.saving or b.moving:
                raise ValueError(f"{b.name} is being saved or moved")
        host = await self.core.hosts.get(source.host)
        for b in (*moving, *replaced):
            b.moving = True  # until it is at ``target``: no save writes the old path, no watch reports it gone
        try:
            with self.core.tracer.span("buffers.move", buffers=len(moving)):
                if await self._on_disk(host, source, moving):
                    await host.rename(source.path, target.path, overwrite=overwrite)
                elif await self._stat(host, target) is not None:
                    raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target.path))
                for b in replaced:
                    b.moving = False
                    if not b.modified:
                        self._close(b)
                for b in moving:
                    location = b.location
                    if b.closed or location is None:
                        continue
                    previous, adopt = b.directory, _moved_from(b)
                    to = Location(target.host, target.path / location.path.relative_to(source.path))
                    await self._move_to(b, to)
                    b.moving = False
                    self._moved(b, location, previous, adopt)
        finally:
            for b in (*moving, *replaced):
                b.moving = False
        self.core.publish(FileMoved(scope=GLOBAL_PATH, source=source, target=target))

    async def _on_disk(self, host: Host, source: Location, moving: Sequence[BufferImpl]) -> bool:
        """Whether there is a file to rename: not for a new file's Buffer
        that was never saved. A file that has gone is left to ``rename`` to report."""
        new = any(b.location == source and b.disk_stat is None for b in moving)
        return not new or await self._stat(host, source) is not None

    def _under(self, location: Location) -> list[BufferImpl]:
        return [b for b in self._buffers.values() if b.location is not None and b.location.is_within(location)]

    def _check_free(self, b: BufferImpl, to: Location) -> None:
        other = self.find(to)
        if other is not None and other is not b:
            raise ValueError(f"{other.name} is already open at {to.uri()}")

    async def _move_to(self, b: BufferImpl, to: Location) -> None:
        """Point ``b`` at ``to``: its name, directory's Configs, watch and
        Buffer Type follow. The caller publishes ``BufferMoved``."""
        if to.parent != b.directory:
            await self._enter_directory(to)
        if b.location is None or b.location.path.name != to.path.name:
            b.name_ = self._unique(to.path.name or "/", besides=b)
        b.location_ = to
        self.watch(b)
        if not b.type_explicit:
            self.retype(b, *self.core.buffer_types.choose(b))

    async def revert(self, buffer: Buffer) -> None:
        disk = await self.read_disk(buffer)
        if disk.stat is None:
            raise FileNotFoundError(str(buffer.location.path) if buffer.location else buffer.name)
        self.sync(buffer, disk, disk.text)

    async def read_disk(self, buffer: Buffer, *, max_bytes: int | None = None) -> DiskFile:
        b = self._impl(buffer)
        location = b.location
        if location is None:
            raise ValueError(f"{b.name} has no Location")
        host = await self.core.hosts.get(location.host)
        try:
            data, stat = await host.read(location.path, max_bytes=max_bytes)
        except FileNotFoundError:
            return DiskFile("", None, b.codec)
        decoded = self.core.codec.decode(data)
        return DiskFile(decoded.text, stat, None if decoded.read_only else decoded.info)

    def sync(self, buffer: Buffer, disk: DiskFile, text: str) -> None:
        b = self._impl(buffer)
        if b.location is None:
            raise ValueError(f"{b.name} has no Location")
        with self.core.tracer.span("buffers.sync"):
            edits = _line_diff(b.text, text)
            if edits:
                with acting(self.core.disk):
                    b.apply_as_own_group(edits)
            else:
                b.commit_pending()
            if disk.stat is not None:
                if (b.codec_ is None) != (disk.codec is None):
                    b.set_read_only(disk.codec is None)
                b.codec_ = disk.codec
                b.disk_text_ = b.text if text == disk.text else self.core.new_storage(text=disk.text).snapshot()
            b.disk_stat_ = disk.stat
            b.disk_changed_ = None
            if disk.stat is not None and text == disk.text:
                b.mark_saved()
            else:
                b.mark_unsaved()
            self.core.invalidate()

    # --- directories -------------------------------------------------------------------

    async def _enter_directory(self, location: Location) -> None:
        """Before a file Buffer comes to be at ``location``: discover its
        Workspace and read the config files of its directory's chain."""
        await self.core.workspaces.discover(location)
        await self.core.workspaces.read_directories(location.parent)

    def set_directory(self, buffer: Buffer, directory: Location) -> None:
        b = self._impl(buffer)
        if not isinstance(directory, Location):
            raise TypeError(f"set_directory takes a Location, not {type(directory).__name__}")
        if b.location is not None:
            raise ValueError(f"{b.name} is a file's Buffer: its directory is the file's")
        previous = b.directory
        if directory.host != previous.host:
            raise ValueError(f"{b.name} is on {previous.host}; a Buffer never changes Host")
        owner = running()
        # Every Agent Session is within the core, whose Buffers still aren't its own.
        if (b.owner_ is None or owner is None or not owner.within(b.owner_)
                or (owner.agent_session and not b.owner_.agent_session)):
            raise PermissionError(f"only {b.name}'s owner may move it")
        if directory == previous:
            return
        b.directory_ = directory
        self._moved(b, None, previous, None)

    def _moved(self, b: BufferImpl, previous_location: Location | None, previous_directory: Location,
               adopt: WorkspaceBinding | None) -> None:
        """``b``'s Location or directory changed: its effective Workspace
        (``adopt`` from where it was), Activation Rules again, and Configs
        too if the directory (so the Scope path) changed, then
        ``BufferMoved`` and any ``BufferWorkspaceChanged``."""
        with self.core.tracer.span("buffers.moved"):
            rebound = self._rebind(b, b.binding_, adopt)
            if b.directory != previous_directory:
                self.core.extensions.refresh(b)
                for view in self.core.clients.views_showing(b):
                    self.core.extensions.refresh(view)
            else:
                self.core.extensions.reconcile(b)
            self.core.publish(BufferMoved(scope=b.scope_path, buffer=b.id, location=b.location,
                                          previous_location=previous_location, directory=b.directory,
                                          previous_directory=previous_directory))
            if rebound is not None:
                self.core.publish(rebound)
            self.core.invalidate()

    # --- the effective Workspace ---------------------------------------------------------

    def set_workspace(self, buffer: Buffer, workspace: Workspace | None) -> None:
        b = self._impl(buffer)
        if workspace is None:
            self._announce(b, self._rebind(b, None, None))
            return
        if workspace.root.host != b.directory.host:
            raise ValueError(f"{b.name} is on {b.directory.host}; its Workspace must be too")
        chosen = WorkspaceBinding(workspace, WorkspaceReasonKind.CHOSEN, workspace.root)
        self._announce(b, self._rebind(b, chosen, None))

    def rebind_within(self, root: Location) -> None:
        """A Workspace opened at ``root``: the Buffers beneath it may now lie
        in it, an ADOPTED one becoming OWN. Or its markers came or went:
        the Buffers beneath may lie in another one, or in none."""
        for b in list(self._buffers.values()):
            if b.directory.is_within(root):
                self._announce(b, self._rebind(b, b.binding_, None))

    def _rebind(self, b: BufferImpl, kept: WorkspaceBinding | None,
                adopt: WorkspaceBinding | None) -> BufferWorkspaceChanged | None:
        """Derive ``b``'s binding again (``Buffer.workspace_binding``), keeping
        ``kept`` if CHOSEN, or if ADOPTED while it lies in no Workspace. The
        Event to publish when it changed."""
        current = b.binding_
        with self.core.tracer.span("buffers.workspace") as span:
            binding = _derive(self.core.workspaces.workspace_of(b.directory), b.directory, kept, adopt)
            span.set("kind", Label(binding.kind.value if binding is not None else "none"))
            span.set("changed", binding != current)
        if binding == current:
            return None
        b.binding_ = binding
        return BufferWorkspaceChanged(scope=b.scope_path, buffer=b.id, binding=binding, previous=current)

    def _announce(self, b: BufferImpl, changed: BufferWorkspaceChanged | None) -> None:
        """Activation Rules again for a changed binding, then the Event."""
        if changed is None:
            return
        self.core.extensions.reconcile(b)
        for view in self.core.clients.views_showing(b):
            self.core.extensions.reconcile(view)
        self.core.publish(changed)
        self.core.invalidate()

    # --- Buffer Types ------------------------------------------------------------------

    def set_type(self, buffer: Buffer, type: BufferType | None) -> None:
        b = self._impl(buffer)
        who = actor()
        if b.owner_ is not None and (who is None or who.plugin != b.owner_.plugin):
            raise PermissionError(f"{b.name} was made by {b.owner_.plugin}, which types it")
        if b.type.owned:
            raise PermissionError(f"{b.name} is of the owned type {b.type.name!r}, given only at creation")
        if type is None:
            b.type_explicit = False
            self.retype(b, *self.core.buffer_types.choose(b))
            return
        t = self.core.buffer_types.given(type)
        b.type_explicit = True
        self.retype(b, t, Provenance(actor_name(), b.scope))

    def retype(self, b: BufferImpl, type: BufferType, provenance: Provenance | None) -> None:
        """Give ``b`` the registered ``type``. If its name changes: Activation
        Rules, then each View's initial View Types, then ``BufferTypeChanged``."""
        previous = b.type
        b.type_, b.type_provenance = type, provenance
        if previous == type:
            return
        with self.core.tracer.span("buffers.retype"):
            self.core.extensions.reconcile(b)
            views = self.core.clients.views_showing(b)
            for view in views:
                self.core.extensions.reconcile(view)
            for view in views:
                if not view.is_prompt:
                    view.take_initial_types()
            self.core.publish(BufferTypeChanged(scope=b.scope_path, buffer=b.id, type=b.type, previous=previous,
                                                provenance=provenance))

    # --- watching -------------------------------------------------------------------

    def watch(self, b: BufferImpl) -> None:
        """Watch ``b``'s file, publishing ``FileChangedOnDisk`` for changes
        that aren't kelpye's own save. Only the file's current stat decides,
        compared with ``disk_stat``: a save replaces the file by rename, so the
        watcher may report it as a deletion and creation.
        """
        b.stop_watching()
        location = b.location
        if location is None:
            return

        async def check() -> None:
            if b.saving or b.moving:
                return
            kind = self._external(b, await self._stat(host, location))
            if kind is None or b.moving or b.location != location:
                return
            b.disk_changed_ = kind
            self.core.invalidate()
            self.core.publish(FileChangedOnDisk(scope=b.scope_path, buffer=b.id, change=FsChange(location.path, kind)),
                              source="core")

        async def run() -> None:
            nonlocal host
            host = await self.core.hosts.get(location.host)
            changes = host.watch(location.path)
            try:
                await check()  # a change since the file was read, before the watch began
                async for _ in changes:
                    await check()
            finally:
                await changes.aclose()  # type: ignore[attr-defined]

        host: Host

        task = self.core.spawn_detached(run(), name=f"watch {b.name}")
        b.stop_watching = task.cancel

    @staticmethod
    async def _stat(host: Host, location: Location) -> FileStat | None:
        try:
            return await host.stat(location.path)
        except FileNotFoundError:
            return None

    @staticmethod
    def _external(b: BufferImpl, now: FileStat | None) -> ChangeKind | None:
        """How the file differs from what ``b`` last took in, or None."""
        known = b.disk_stat
        if now is None:
            return None if known is None else ChangeKind.DELETED
        if known is None:
            return ChangeKind.CREATED
        same = (now.size, now.mtime_ns) == (known.size, known.mtime_ns)
        return None if same else ChangeKind.MODIFIED

    # --- lookup ---------------------------------------------------------------------

    def get(self, id: BufferId) -> BufferImpl | None:
        return self._buffers.get(id)

    def find(self, location: Location) -> BufferImpl | None:
        for b in self._buffers.values():
            if b.location == location:
                return b
        return None

    def named(self, name: str) -> BufferImpl | None:
        return next((b for b in self._buffers.values() if b.name == name), None)

    def all(self, *, unlisted: bool = False) -> Sequence[BufferImpl]:
        return [b for b in self._mru if unlisted or b.listed]

    def touch(self, buffer: BufferImpl) -> None:
        """Mark ``buffer`` most recently shown."""
        if buffer in self._mru:
            self._mru.remove(buffer)
            self._mru.insert(0, buffer)

    # --- closing -------------------------------------------------------------------

    def close(self, buffer: Buffer) -> None:
        b = self._buffers.get(buffer.id)
        if b is None or b is not buffer:
            return
        who = actor()
        if b.user_closes and who is not None and who.agent_session:
            raise PermissionError(f"an Agent Session can't close {b.name}")
        self._close(b)

    def guard_close(self, buffer: Buffer, check: CloseCheck) -> None:
        b = self._impl(buffer)
        owner = running()
        if owner is None or b.owner_ is not owner:
            raise PermissionError(f"only {b.name}'s owner may guard its closing")
        self._guards[b.id] = (owner, check)

    async def close_reasons(self, buffer: Buffer) -> Sequence[str]:
        b = self._buffers.get(buffer.id)
        if b is None or b is not buffer:
            return []
        reasons: list[str] = []
        if b.modified:
            reasons.append(f"{b.name} has unsaved changes")
        guard = self._guards.get(b.id)
        with self.core.tracer.span("buffers.close-reasons", guarded=guard is not None) as span:
            if guard is not None:
                reason = await self._ask_guard(b, *guard)
                if reason is not None:
                    reasons.append(reason)
            span.set("reasons", len(reasons))
        return reasons

    async def _ask_guard(self, b: BufferImpl, owner: Owner, check: CloseCheck) -> str | None:
        """The guard's reason, run as its owner. A guard that fails or
        doesn't answer within ``CLOSE_CHECK_SECONDS`` gives a reason saying
        so; it is abandoned (cancelled), never awaited past the limit.
        """

        async def ask() -> str | None:
            return await check(b)

        with run_as(owner):
            task = self.core.spawn(ask(), owner=owner, name=f"close guard of {b.name}")
        done, _ = await asyncio.wait({task}, timeout=CLOSE_CHECK_SECONDS)
        if not done:
            task.cancel()
            log.warning("the close guard of %s by %s took longer than %ss", b.name, owner.name, CLOSE_CHECK_SECONDS)
            return f"{owner.name} didn't say within {CLOSE_CHECK_SECONDS:g}s whether {b.name} may close"
        if task.cancelled():
            return f"{owner.name}'s check of whether {b.name} may close was cancelled"
        if task.exception() is not None:  # logged against the owner by Core.spawn
            return f"{owner.name}'s check of whether {b.name} may close failed"
        result = task.result()
        if result is None:
            return None
        if not isinstance(result, str):
            log.warning("the close guard of %s by %s returned %s, not str or None", b.name, owner.name,
                        type(result).__name__)
            return f"{owner.name}'s check of whether {b.name} may close gave no reason"
        line = " ".join(result.split())[:_REASON_MAX]
        return line or f"{owner.name} asks to confirm closing {b.name}"

    def close_silently(self, b: BufferImpl) -> None:
        """Close a Buffer made with ``create_unowned(silent=True)``."""
        self._close(b, silent=True)

    def _close(self, b: BufferImpl, *, silent: bool = False) -> None:
        if b.closed or self._buffers.get(b.id) is not b:
            return
        b.commit_pending()
        self._mru.remove(b)
        del self._buffers[b.id]
        self.core.clients.buffer_closing(b)
        b.closed = True
        b.untrack_owner()
        self._guards.pop(b.id, None)
        b.stop_watching()
        self.core.scopes.close(b.scope)
        if not silent:
            self.core.publish(BufferClosed(scope=b.scope_path, buffer=b.id))

    def _impl(self, buffer: Buffer) -> BufferImpl:
        b = self._buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} isn't open")
        return b


def _derive(own: Workspace | None, directory: Location, kept: WorkspaceBinding | None,
            adopt: WorkspaceBinding | None) -> WorkspaceBinding | None:
    """The precedence of ``Buffer.workspace_binding``: ``own`` is the
    Workspace ``directory`` lies in."""
    if kept is not None and kept.kind is WorkspaceReasonKind.CHOSEN:
        return kept
    if own is not None:
        return WorkspaceBinding(own, WorkspaceReasonKind.OWN, directory)
    for b in (kept, adopt):
        if b is not None and b.kind is WorkspaceReasonKind.ADOPTED and b.via.host == directory.host:
            return b
    return None


def _adoption(context: Buffer | Workspace | None) -> WorkspaceBinding | None:
    """What ``open(context=)`` offers a Buffer lying in no Workspace."""
    if isinstance(context, Workspace):
        return WorkspaceBinding(context, WorkspaceReasonKind.ADOPTED, context.root)
    if context is None or (by := context.workspace_binding) is None:
        return None
    return WorkspaceBinding(by.workspace, WorkspaceReasonKind.ADOPTED, by.via, context.location)


def _moved_from(b: BufferImpl) -> WorkspaceBinding | None:
    """What a file Buffer moved by ``save(to=)`` or ``move`` keeps if
    it lands in no Workspace: the Workspace it had, through the same
    ``via``, and its ``referrer``. Moving is no reference, so one adopted
    by an open, or moved out of the Workspace it lay in, stays without
    one (and its own root markers are still looked for: lsp)."""
    by = b.binding_
    if by is None:
        return None
    return WorkspaceBinding(by.workspace, WorkspaceReasonKind.ADOPTED, by.via, by.referrer)


def _lines(text: str) -> list[str]:
    """``text`` split after each ``"\\n"``, keeping it."""
    parts = text.split("\n")
    return [p + "\n" for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _line_diff(old: Text, new: str) -> list[TextEdit]:
    """Edits turning ``old`` into ``new`` that touch only the changed lines."""
    a, b = _lines(str(old)), _lines(new)
    last = old.line_count - 1
    end = Position(last, len(old.line(last)))

    def at(i: int) -> Position:
        return Position(i, 0) if i < old.line_count else end

    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return [
        TextEdit(Range(at(i1), at(i2)), "".join(b[j1:j2]))
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag != "equal"
    ]
