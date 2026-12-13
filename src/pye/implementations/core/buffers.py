"""The Buffer registry: create, open, save, close and save transforms (WP3,
text). ``UserApi.patch`` docs cite ``Buffers.save`` by this path.

Status: create/create_unowned/get/find/all/close/touch, ``open`` (read,
decode, Workspace discovery, Activation Rules) and a basic ``save`` are
implemented, the file of every open Buffer is watched for
``FileChangedOnDisk``, and ``sync`` (and ``revert``, built on it) applies the
file as a line diff (``difflib``). Full save-transform semantics (dropping a transform's edits
when the Buffer changed while it awaited) are WP3's.
"""

from __future__ import annotations

import asyncio
import difflib
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING

from pye.implementations.core.buffer import BufferImpl
from pye.implementations.core.owners import Owner, acting, actor, run_as, running
from pye.interfaces import core_settings
from pye.interfaces.config.scope import ScopeKind, ScopeRef
from pye.interfaces.hosts.host import ChangeKind, FileKind, FileStat, FsChange, Host
from pye.interfaces.hosts.location import Location
from pye.interfaces.runtime.command import SaveTransform
from pye.interfaces.runtime.events import BufferClosed, BufferCreated, BufferSaved, FileChangedOnDisk
from pye.interfaces.text.buffer import Buffer, BufferId, DiskFile
from pye.interfaces.text.codec import CodecInfo, Newline
from pye.interfaces.text.text import Position, Range, Text, TextEdit

if TYPE_CHECKING:
    from pye.implementations.core.core import Core

NEW_FILE_CODEC = CodecInfo("utf-8", Newline.LF)


@dataclass(eq=False, slots=True)
class _Transform:
    fn: SaveTransform
    order: int
    seq: int
    owner: Owner


class Buffers:
    """Implements ``pye.interfaces.text.buffer.Buffers``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._ids = count(1)
        self._buffers: dict[BufferId, BufferImpl] = {}
        self._mru: list[BufferImpl] = []  # most recently shown first
        self._opening: dict[Location, asyncio.Future[BufferImpl]] = {}
        self._transforms: list[_Transform] = []
        self._transform_seq = count()

    # --- creating ------------------------------------------------------------------

    def _unique(self, name: str) -> str:
        taken = {b.name for b in self._buffers.values()}
        if name not in taken:
            return name
        n = 2
        while f"{name}<{n}>" in taken:
            n += 1
        return f"{name}<{n}>"

    def _add(self, buffer: BufferImpl, *, silent: bool = False) -> BufferImpl:
        self._buffers[buffer.id] = buffer
        self._mru.append(buffer)
        self.core.scopes.open(buffer.ref, lambda: buffer.scope)
        if buffer.owner_ is not None:
            buffer.untrack_owner = buffer.owner_.track(lambda: self._close(buffer))
        if not buffer.closed and not silent:
            self.core.publish(BufferCreated(scope=buffer.scope, buffer=buffer.id))
            self.core.extensions.reconcile(buffer)
        return buffer

    def _new_id(self) -> BufferId:
        return BufferId(f"b{next(self._ids)}")

    def create(self, name: str, *, text: str = "", listed: bool = True, read_only: bool = False) -> BufferImpl:
        b = BufferImpl(self.core, self._new_id(), self._unique(name), owner=running(), text=text,
                       listed=listed, read_only=read_only)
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
    ) -> BufferImpl:
        """A Buffer with owner None (``*scratch*``, prompt input, ``*init-error*``).
        ``silent`` skips ``BufferCreated`` and Activation Rules.
        """
        b = BufferImpl(self.core, self._new_id(), self._unique(name), owner=None, text=text, listed=listed,
                       read_only=read_only, masked=masked, history=history)
        return self._add(b, silent=silent)

    async def open(self, location: Location, *, force_large: bool = False) -> BufferImpl:
        existing = self.find(location)
        if existing is not None:
            return existing
        pending = self._opening.get(location)
        if pending is not None:
            return await asyncio.shield(pending)
        future: asyncio.Future[BufferImpl] = asyncio.get_running_loop().create_future()
        self._opening[location] = future
        try:
            buffer = await self._load(location, force_large)
            future.set_result(buffer)
            return buffer
        except BaseException as e:
            future.set_exception(e)
            future.exception()  # retrieved: awaiting callers get it re-raised
            raise
        finally:
            del self._opening[location]

    async def _load(self, location: Location, force_large: bool) -> BufferImpl:
        host = await self.core.hosts.get(location.host)
        limit = None if force_large else self.core.settings.get(core_settings.FILES_MAX_SIZE, (ScopeRef(ScopeKind.USER), ScopeRef(ScopeKind.DEFAULT)))
        try:
            data, stat = await host.read(location.path, max_bytes=limit)
        except FileNotFoundError:
            data, stat = None, None
        if stat is not None and stat.kind is FileKind.DIRECTORY:
            raise IsADirectoryError(str(location.path))
        await self.core.workspaces.discover(location)
        if data is None:
            text, codec, read_only = "", NEW_FILE_CODEC, False
        else:
            decoded = self.core.codec.decode(data)
            text, read_only = decoded.text, decoded.read_only
            codec = None if decoded.read_only else decoded.info
        b = BufferImpl(self.core, self._new_id(), self._unique(location.path.name or "/"), owner=None, text=text,
                       location=location, read_only=read_only, codec=codec, disk_stat=stat)
        if data is not None:
            b.disk_text_ = b.text
        with run_as(None):
            self._add(b)
        self.watch(b)
        return b

    # --- saving ----------------------------------------------------------------------

    def add_save_transform(self, fn: SaveTransform, order: int, owner: Owner) -> None:
        t = _Transform(fn, order, next(self._transform_seq), owner)
        self._transforms.append(t)
        self.core.scopes.own(owner, ScopeRef(ScopeKind.USER), lambda: self._transforms.remove(t))

    async def save(self, buffer: Buffer, *, to: Location | None = None, force: bool = False) -> None:
        b = self._impl(buffer)
        if to is None and b.location is None:
            raise ValueError(f"{b.name} has no Location")
        if to is None and b.codec is None:
            raise ValueError(f"{b.name} couldn't be decoded; save it with to=")
        if to is not None:
            other = self.find(to)
            if other is not None and other is not b:
                raise ValueError(f"{other.name} is already open at {to.uri()}")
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
        data = self.core.codec.encode(str(b.text), b.codec or NEW_FILE_CODEC)
        expect = None if force or to is not None else (b.disk_stat if b.disk_stat is not None else "absent")
        b.saving = True
        try:
            b.disk_stat_ = await host.write(target.path, data, expect=expect)
        finally:
            b.saving = False
        if to is not None:
            b.location_ = to
            b.codec_ = b.codec_ or NEW_FILE_CODEC
            self.core.scopes.open(b.ref, lambda: b.scope)
            self.watch(b)
        b.disk_text_ = b.text
        b.disk_changed_ = None
        b.mark_saved()
        self.core.publish(BufferSaved(scope=b.scope, buffer=b.id, location=target))
        if to is not None:
            self.core.extensions.reconcile(b)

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

    # --- watching -------------------------------------------------------------------

    def watch(self, b: BufferImpl) -> None:
        """Watch ``b``'s file, publishing ``FileChangedOnDisk`` for changes
        that aren't pye's own save. Only the file's current stat decides,
        compared with ``disk_stat``: a save replaces the file by rename, so the
        watcher may report it as a deletion and creation.
        """
        b.stop_watching()
        location = b.location
        if location is None:
            return

        async def check() -> None:
            if b.saving:
                return
            kind = self._external(b, await self._stat(host, location))
            if kind is None:
                return
            b.disk_changed_ = kind
            self.core.invalidate()
            self.core.publish(FileChangedOnDisk(scope=b.scope, buffer=b.id, change=FsChange(location.path, kind)),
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

    def all(self) -> Sequence[BufferImpl]:
        return [b for b in self._mru if b.listed]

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
        b.stop_watching()
        self.core.scopes.close(b.ref)
        if not silent:
            self.core.publish(BufferClosed(scope=b.scope, buffer=b.id))

    def _impl(self, buffer: Buffer) -> BufferImpl:
        b = self._buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} isn't open")
        return b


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
