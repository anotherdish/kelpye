"""The files of sessions: which checkpoint store holds them, and putting
back what Turns changed (``AgentSessions.plan_files``, ``restore_files``)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import posixpath
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from kelpye.implementations.conversations.checkpoints import Blob, CheckpointFailed, Checkpoints, blob_id, root_of
from kelpye.implementations.conversations.model import ConversationModel
from kelpye.implementations.conversations.restoring import PathChange, Step, changes, steps_between
from kelpye.interfaces import core_settings
from kelpye.interfaces.hosts.host import Expect, HostError
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.runtime.agent_sessions import (
    Diff,
    FileAction,
    FileChange,
    FilePlan,
    FileReview,
    Restored,
    SessionId,
    ToolCall,
    ToolKind,
    TreeId,
    Turn,
    TurnId,
)
from kelpye.interfaces.ui.client import default_state_dir

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.conversations")

WARM_SECONDS = 300.0
_CHANGING = (ToolKind.EDIT, ToolKind.DELETE, ToolKind.MOVE)


class FilesOf:
    """The stores in use, by Host and root."""

    def __init__(self, core: Core, sessions: Callable[[], Collection[SessionId]]) -> None:
        self.core = core
        self._sessions = sessions
        self._stores: dict[tuple[HostId, PurePosixPath], Checkpoints] = {}

    async def store(self, cwd: Location) -> Checkpoints | None:
        """The store for a session in ``cwd``; None where no checkpoints are taken."""
        if self._limit() == 0:
            return None
        host = await self.core.hosts.get(cwd.host)
        state = PurePosixPath(default_state_dir()) if cwd.host == LOCAL else host.home / ".local/state/kelpye"
        root = await root_of(host, cwd.path, state)
        if root is None:
            return None
        found = self._stores.get((cwd.host, root))
        if found is None or found.host is not host:
            opened = await Checkpoints.open(host, root, state)
            found = self._stores.get((cwd.host, root))  # another may have opened it meanwhile
            if opened is not None and (found is None or found.host is not host):
                found = self._stores[cwd.host, root] = opened
        return found

    def _limit(self) -> int:
        return self.core.settings.get(core_settings.AGENT_CHECKPOINT_MB) * 1024 * 1024

    async def warm(self, cwd: Location) -> None:
        with contextlib.suppress(TimeoutError, CheckpointFailed, OSError, HostError):
            async with asyncio.timeout(WARM_SECONDS):
                store = await self.store(cwd)
                if store is not None:
                    await store.warm()

    async def trim(self, store: Checkpoints) -> None:
        try:
            await store.trim(self._limit(), self._sessions())
        except CheckpointFailed as e:
            log.warning("trimming checkpoints failed: %s", e)

    async def drop(self, model: ConversationModel) -> None:
        try:
            store = await self.store(model.directory)
            if store is not None:
                await store.drop(model.id)
        except (CheckpointFailed, OSError, HostError) as e:
            log.warning("dropping the checkpoints of session %s failed: %s", model.id, e)

    # --- planning -----------------------------------------------------------------------------

    async def steps(self, store: Checkpoints, model: ConversationModel, to: TurnId | None, undo: bool) -> list[Step]:
        """Raises CheckpointFailed where a Turn's checkpoint is missing."""
        if undo:
            if model.undo is None:
                raise CheckpointFailed("no files were restored since the last turn")
            return [Step(await store.changes(model.undo.after, model.undo.before))]
        back, forth = steps_between(model.turns, model.files_at, to)
        out: list[Step] = []
        for turn, undone in (*((t, True) for t in back), *((t, False) for t in forth)):
            files = turn.files
            if files is None or files.end is None:
                raise CheckpointFailed("a turn in between has no checkpoint of its files")
            a, b = (files.end, files.start) if undone else (files.start, files.end)
            out.append(Step(await store.changes(a, b), frozenset(files.yours),
                            await self._reported(store, model, turn) if files.shared else None))
        return out

    async def _reported(self, store: Checkpoints, model: ConversationModel, turn: Turn) -> frozenset[str]:
        """The paths the agent said it changed during ``turn``."""
        paths: set[str] = set()
        for e in model.entries.values():
            if e.turn == turn.id and isinstance(e.body, ToolCall):
                paths.update(c.path for c in e.body.content if isinstance(c, Diff))
                if e.body.tool in _CHANGING:
                    paths.update(x.path for x in e.body.locations)
        out: set[str] = set()
        for path in paths:
            parent, name = posixpath.split(posixpath.normpath(model.directory.path / path))
            real = await store.host.realpath(PurePosixPath(parent)) / name
            if real.is_relative_to(store.root):
                out.add(str(real.relative_to(store.root)))
        return frozenset(out)

    async def changes(self, store: Checkpoints, steps: Sequence[Step], now: TreeId) -> list[PathChange]:
        """What ``steps`` make of the files, merges tried: one that overlaps becomes a review."""
        out: list[PathChange] = []
        for c in changes(steps, await store.files(now)):
            if c.action is FileAction.MERGE:
                assert c.now is not None and c.target is not None
                merged = await store.merge(c.now.oid, c.base.oid, c.target.oid) if c.base is not None else None
                if merged is not None:
                    mode = c.target.mode if c.base is not None and c.now.mode == c.base.mode else c.now.mode
                    c = replace(c, target=Blob(mode, merged))
                else:
                    c = replace(c, action=FileAction.REVIEW, why="changed since in the same places")
            if c.action is FileAction.REVIEW and await self._texts(store, c) is None:
                c = replace(c, action=FileAction.LEAVE, why=f"{c.why}, and it isn't text")
            out.append(c)
        return out

    def plan(self, model: ConversationModel, to: TurnId | None, undo: bool, root: PurePosixPath,
             found: Sequence[PathChange]) -> FilePlan:
        return FilePlan(model.id, to, undo, tuple(self._shown(model, root, c) for c in found))

    def _shown(self, model: ConversationModel, root: PurePosixPath, c: PathChange) -> FileChange:
        return FileChange(Location(model.directory.host, root / c.path), c.action, c.why)

    async def _texts(self, store: Checkpoints, c: PathChange) -> tuple[str, str] | None:
        out: list[str] = []
        for side in (c.base, c.target):
            decoded = self.core.codec.decode(await store.read(side.oid) if side is not None else b"")
            if decoded.read_only:
                return None
            out.append(decoded.text)
        return out[0], out[1]

    # --- restoring ----------------------------------------------------------------------------

    async def restore(self, store: Checkpoints, model: ConversationModel, found: Sequence[PathChange]) -> Restored:
        reviews: list[FileReview] = []
        failed: list[tuple[Location, str]] = []
        for c in sorted(found, key=lambda c: c.action is not FileAction.DELETE):  # a directory may stand where a file goes
            at = Location(model.directory.host, store.root / c.path)
            try:
                if c.action is FileAction.REVIEW:
                    texts = await self._texts(store, c)
                    assert texts is not None
                    reviews.append(FileReview(at, *texts))
                elif c.action is not FileAction.LEAVE:
                    await self._put(store, c)
            except (CheckpointFailed, OSError, HostError) as e:
                failed.append((at, str(e) or type(e).__name__))
        return Restored(tuple(self._shown(model, store.root, c) for c in found), tuple(reviews), tuple(failed))

    async def _put(self, store: Checkpoints, c: PathChange) -> None:
        """Write or delete one file, if it is still as captured and within the root."""
        host = store.host
        path = store.root / c.path
        if await host.realpath(path) != path:  # a link the agent may have planted
            raise CheckpointFailed("it now lies elsewhere, through a link")
        expect: Expect = "absent"
        if c.now is not None:
            data, expect = await host.read(path)
            if blob_id(data) != c.now.oid:
                raise CheckpointFailed("it changed meanwhile")
        if c.target is None:
            await host.remove(path)
            return
        data = await store.read(c.target.oid)
        with contextlib.suppress(FileExistsError):
            if not await self._is_dir(store, path.parent):
                await host.mkdir(path.parent, mode=0o755)
        was = c.now.mode if c.now is not None else "100644"
        mode = None if c.target.mode == was else 0o755 if c.target.mode == "100755" else 0o644
        await host.write(path, data, expect=expect, mode=mode)

    @staticmethod
    async def _is_dir(store: Checkpoints, path: PurePosixPath) -> bool:
        try:
            await store.host.list_dir(path)
        except FileNotFoundError:
            return False
        return True


__all__ = ["FilesOf"]
