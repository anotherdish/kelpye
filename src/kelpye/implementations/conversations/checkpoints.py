"""File checkpoints: what a directory's files were at a moment, as Git trees
in a store of kelpye's own on the directory's Host,
``<state>/checkpoints/<hash of the root>`` (0700). The user's repository is
only read: its index names the files they track.

A checkpoint holds the files Git would (not the ignored ones, unless
tracked), but no untracked file over ``MAX_UNTRACKED``, and nothing of a
nested repository. No configuration, hook, filter or attribute of the
directory's applies in the store, so capturing runs nothing it names and
keeps every byte.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import time
from collections.abc import AsyncGenerator, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, Host, HostError, Process
from kelpye.interfaces.runtime.agent_sessions import SessionId, TreeId

log = logging.getLogger("kelpye.conversations")

MAX_UNTRACKED = 2 * 1024 * 1024
MAX_PATCH = 1024 * 1024
MAX_LOOSE = 4000
"""Loose objects kept before they are packed."""
REFS = "refs/kelpye"
SYMLINK, SUBMODULE = "120000", "160000"
_BATCH = 500
_STALE_LOCK = 60.0
_ATTRIBUTES = b"* -text !eol !ident !filter !working-tree-encoding !merge !diff\n"
_CONFIG = ("core.hooksPath=/dev/null", "core.fsmonitor=false", "core.autocrlf=false", "core.safecrlf=false",
           "core.quotePath=false", "gc.auto=0", "advice.addEmbeddedRepo=false")


class CheckpointFailed(Exception):
    """A checkpoint couldn't be taken or read."""


@dataclass(frozen=True, slots=True)
class Blob:
    """A file in a tree: its Git mode and object id."""

    mode: str
    oid: str


type Side = Blob | None
"""A path's file, or None where there is none."""


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


async def root_of(host: Host, cwd: PurePosixPath, state: PurePosixPath) -> PurePosixPath | None:
    """What a session in ``cwd`` has checkpoints of: the repository ``cwd`` lies in, else ``cwd``.
    None when that would hold the home directory or kelpye's own state."""
    cwd = await host.realpath(cwd)
    kept = [await host.realpath(p) for p in (host.home, state)]

    def allowed(root: PurePosixPath) -> bool:
        return not any(p.is_relative_to(root) for p in kept)

    if not allowed(cwd):
        return None
    for root in (cwd, *cwd.parents):
        if not allowed(root):
            break
        with contextlib.suppress(OSError, HostError):
            await host.stat(root / ".git")
            return root
    return cwd


class Checkpoints:
    """The store of one root. One operation runs at a time."""

    def __init__(self, host: Host, git: PurePosixPath, root: PurePosixPath, dir: PurePosixPath) -> None:
        self.host = host
        self.root = root
        self.dir = dir
        self._git = str(git)
        self._lock = asyncio.Lock()
        self._ready = False
        self._excludes: str | None = None  # the user's core.excludesFile

    @classmethod
    async def open(cls, host: Host, root: PurePosixPath, state: PurePosixPath) -> Checkpoints | None:
        """None when ``host`` has no Git outside ``root``."""
        git = await host.which("git", exclude=root)
        if git is None:
            return None
        name = hashlib.sha256(os.fsencode(str(root))).hexdigest()[:24]
        return cls(host, git, root, state / "checkpoints" / name)

    # --- running Git -------------------------------------------------------------------------

    def _env(self, index: PurePosixPath | None) -> dict[str, str]:
        dir = str(self.dir)
        return {
            "GIT_DIR": dir, "GIT_COMMON_DIR": dir, "GIT_WORK_TREE": str(self.root),
            "GIT_INDEX_FILE": str(index or self.dir / "index"), "GIT_OBJECT_DIRECTORY": f"{dir}/objects",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": "", "GIT_NAMESPACE": "",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_COUNT": "0",
            "GIT_CONFIG_PARAMETERS": "", "GIT_ATTR_NOSYSTEM": "1", "GIT_LITERAL_PATHSPECS": "1",
            "GIT_TERMINAL_PROMPT": "0", "GIT_DEFAULT_HASH": "sha1", "GIT_DEFAULT_REF_FORMAT": "files", "LC_ALL": "C",
        }

    async def _run(self, *args: str, stdin: bytes = b"", index: PurePosixPath | None = None,
                   ok: Collection[int] = (0,), limit: int | None = None) -> bytes:
        config = [x for c in (*_CONFIG, *([f"core.excludesFile={self._excludes}"] if self._excludes else ()))
                  for x in ("-c", c)]
        process = await self.host.spawn([self._git, "--no-pager", *config, *args], cwd=self.root, env=self._env(index))
        status, out, err = await _finish(process, stdin, limit)
        if status not in ok and not (limit is not None and len(out) >= limit):
            raise CheckpointFailed(f"git {args[0]} failed: {err.decode(errors='replace').strip()[:300]}")
        return out

    @contextlib.asynccontextmanager
    async def _using(self) -> AsyncGenerator[None]:
        async with self._lock:
            try:
                if not self._ready:
                    await self._prepare()
                    self._ready = True
                yield
            except asyncio.CancelledError:  # Git was killed: the lock it held is ours to clear
                with contextlib.suppress(OSError, HostError):
                    await asyncio.shield(self.host.remove(self.dir / "index.lock"))
                raise
            except (OSError, HostError) as e:
                raise CheckpointFailed(str(e)) from e

    async def _prepare(self) -> None:
        await self.host.mkdir(self.dir.parent, mode=0o700)
        await self.host.mkdir(self.dir, mode=0o700)
        await self._run("init", "--quiet", "--template=")
        await self.host.mkdir(self.dir / "info", mode=0o700)
        await self.host.write(self.dir / "info" / "attributes", _ATTRIBUTES, expect=None)
        with contextlib.suppress(FileNotFoundError):
            lock = self.dir / "index.lock"
            if time.time() - (await self.host.stat(lock)).mtime_ns / 1e9 > _STALE_LOCK:
                await self.host.remove(lock)
        process = await self.host.spawn([self._git, "config", "--global", "--type=path", "--get", "core.excludesFile"],
                                        cwd=self.host.home)
        status, out, _ = await _finish(process, b"", None)
        self._excludes = os.fsdecode(out).strip() if status == 0 else None

    # --- capturing ----------------------------------------------------------------------------

    async def capture(self, session: SessionId, name: str) -> TreeId:
        """The files as they are now, kept until ``drop`` or ``trim``."""
        async with self._using():
            tree = await self._capture()
            ref = f"{REFS}/{time.time_ns() // 1_000_000:013d}/{session}/{name}"
            await self._run("update-ref", ref, tree)
            return tree

    async def warm(self) -> None:
        """Take in the files, so that the next capture has only changes to look at."""
        async with self._using():
            await self._capture()

    async def _capture(self) -> TreeId:
        await self._run("add", "-u", "--ignore-errors", ok=(0, 1))
        repository = await self._repository()
        excludes = (f"--exclude-from={repository[1]}",) if repository is not None and repository[1] is not None else ()
        new = {p for p in _split(await self._run("ls-files", "-z", "--others", "--exclude-standard", *excludes))
               if not p.endswith("/")}  # a nested repository
        tracked: set[str] = set()
        if repository is not None:
            with contextlib.suppress(CheckpointFailed):  # an index this Git can't read
                index = repository[0]
                staged = _split(await self._run("ls-files", "-z", "--stage", index=index))
                gone = set(_split(await self._run("ls-files", "-z", "--deleted", index=index)))
                ours = set(_split(await self._run("ls-files", "-z")))
                tracked = {p for meta, _, p in (s.partition("\t") for s in staged)
                           if not meta.startswith(SUBMODULE) and p not in gone and p not in ours}
        add = tracked | new - set(await self._large(sorted(new - tracked)))
        if add:
            await self._run("add", "-f", "--ignore-errors", "--pathspec-from-file=-", "--pathspec-file-nul",
                            stdin=b"\0".join(map(os.fsencode, sorted(add))), ok=(0, 1))
        return TreeId((await self._run("write-tree")).decode().strip())

    async def _repository(self) -> tuple[PurePosixPath, PurePosixPath | None] | None:
        """The index and the exclude file of the user's repository at the root."""
        dir = self.root / ".git"
        try:
            if (await self.host.stat(dir)).kind is not FileKind.DIRECTORY:  # a worktree's
                line = (await self.host.read(dir, max_bytes=65536))[0]
                dir = self.root / os.fsdecode(line).removeprefix("gitdir:").strip()
            await self.host.stat(dir / "index")
        except (OSError, HostError):
            return None
        exclude: PurePosixPath | None = dir / "info" / "exclude"
        try:
            await self.host.stat(dir / "info" / "exclude")
        except (OSError, HostError):
            exclude = None
        return dir / "index", exclude

    async def _large(self, paths: Sequence[str]) -> list[str]:
        """Those over ``MAX_UNTRACKED``."""
        out: list[str] = []
        for i in range(0, len(paths), _BATCH):
            process = await self.host.spawn(
                ["find", *(f"./{p}" for p in paths[i:i + _BATCH]), "-prune", "-type", "f",
                 "-size", f"+{MAX_UNTRACKED // 512}", "-print0"], cwd=self.root)
            _, found, _ = await _finish(process, b"", None)  # a file that went away meanwhile isn't large
            out += [p.removeprefix("./") for p in _split(found)]
        return out

    # --- reading ------------------------------------------------------------------------------

    async def changes(self, a: TreeId, b: TreeId) -> dict[str, tuple[Side, Side]]:
        """What differs from ``a`` to ``b``, by path relative to the root."""
        async with self._using():
            await self._check(a, b)
            fields = iter(_split(await self._run("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", a, b)))
            out: dict[str, tuple[Side, Side]] = {}
            for meta in fields:
                old, new, old_id, new_id, _ = meta.removeprefix(":").split(" ")
                out[next(fields)] = _side(old, old_id), _side(new, new_id)
            return out

    async def files(self, tree: TreeId) -> dict[str, Blob]:
        async with self._using():
            await self._check(tree)
            out: dict[str, Blob] = {}
            for line in _split(await self._run("ls-tree", "-r", "-z", tree)):
                meta, _, path = line.partition("\t")
                mode, _, oid = meta.split(" ")
                out[path] = Blob(mode, oid)
            return out

    async def read(self, oid: str) -> bytes:
        async with self._using():
            return await self._run("cat-file", "blob", oid)

    async def merge(self, now: str, base: str, target: str) -> str | None:
        """The file with both the changes from ``base`` to ``now`` and to ``target``; None where they overlap."""
        async with self._using():
            try:
                return (await self._run("merge-file", "--object-id", now, base, target)).decode().strip()
            except CheckpointFailed:  # binary, a conflict, or a Git without --object-id
                return None

    async def patch(self, a: TreeId, b: TreeId) -> str:
        """The changes from ``a`` to ``b`` as a unified diff, cut at ``MAX_PATCH`` bytes."""
        async with self._using():
            await self._check(a, b)
            out = await self._run("diff-tree", "-r", "-p", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                                  a, b, limit=MAX_PATCH)
            return out[:MAX_PATCH].decode(errors="replace") + ("\n… cut here\n" if len(out) >= MAX_PATCH else "")

    async def _check(self, *trees: TreeId) -> None:
        for tree in trees:
            try:
                await self._run("cat-file", "-e", f"{tree}^{{tree}}")
            except CheckpointFailed:
                raise CheckpointFailed("its checkpoint was dropped to save space") from None

    # --- keeping it small ---------------------------------------------------------------------

    async def drop(self, session: SessionId) -> None:
        """Forget ``session``'s checkpoints."""
        async with self._using():
            await self._delete(r for r in await self._refs() if r.split("/")[3] == session)
            await self._run("gc", "--quiet", "--prune=now")

    async def trim(self, max_bytes: int, keep: Collection[SessionId]) -> None:
        """Drop the checkpoints of sessions not in ``keep``, a day after they
        were taken, then the oldest until the store is within ``max_bytes``."""
        async with self._using():
            refs = await self._refs()
            old = f"{(time.time() - 86400) * 1000:013.0f}"
            orphans = [r for r in refs if r.split("/")[3] not in keep and r.split("/")[2] < old]
            await self._delete(orphans)
            refs = [r for r in refs if r not in set(orphans)]
            size, loose = await self._size()
            if orphans or loose > MAX_LOOSE or size > max_bytes:
                await self._run("gc", "--quiet", "--prune=now")
                size, _ = await self._size()
            while size > max_bytes and refs:
                cut = (len(refs) + 1) // 2
                await self._delete(refs[:cut])
                refs = refs[cut:]
                await self._run("gc", "--quiet", "--prune=now")
                size, _ = await self._size()

    async def _refs(self) -> list[str]:
        """Oldest first."""
        return (await self._run("for-each-ref", "--format=%(refname)", "--sort=refname", REFS)).decode().split()

    async def _delete(self, refs: Iterable[str]) -> None:
        lines = "".join(f"delete {r}\n" for r in refs)
        if lines:
            await self._run("update-ref", "--stdin", stdin=lines.encode())

    async def _size(self) -> tuple[int, int]:
        """Bytes stored, and how many objects aren't packed."""
        counts: Mapping[str, str] = dict(
            line.split(": ", 1) for line in (await self._run("count-objects", "-v")).decode().splitlines())
        return (int(counts["size"]) + int(counts["size-pack"])) * 1024, int(counts["count"])


def _side(mode: str, oid: str) -> Side:
    return Blob(mode, oid) if mode != "000000" else None


def _split(out: bytes) -> list[str]:
    return [os.fsdecode(p) for p in out.split(b"\0") if p]


async def _finish(process: Process, stdin: bytes, limit: int | None) -> tuple[int, bytes, bytes]:
    """The exit status, output and errors. Past ``limit`` bytes of output it is killed."""
    out, err = bytearray(), bytearray()

    async def write() -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):  # it exited without reading it all
            if stdin:
                await process.write_stdin(stdin)
            await process.close_stdin()

    async def errors() -> None:
        async for chunk in process.stderr():
            if len(err) < 65536:
                err.extend(chunk)

    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(write())
            group.create_task(errors())
            async for chunk in process.stdout():
                out.extend(chunk)
                if limit is not None and len(out) >= limit:
                    await process.kill()
                    break
        return await process.wait(), bytes(out), bytes(err)
    except BaseException:
        await asyncio.shield(process.kill())
        raise


__all__ = ["MAX_UNTRACKED", "SUBMODULE", "SYMLINK", "Blob", "CheckpointFailed", "Checkpoints", "Side", "blob_id", "root_of"]
