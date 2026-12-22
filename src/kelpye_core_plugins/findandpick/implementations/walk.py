"""A file walker over a Host, honouring ``.gitignore`` and ``.ignore`` files.

Used when ``rg`` isn't installed on the Host (and ``git`` isn't usable).
Ignore files are parsed by ``pathspec`` (MPL-2.0) with Git's semantics, one
spec per directory, and the deeper one decides. An ignored directory isn't
entered, as in Git. ``.git`` is never entered.

Everything goes through the Host, so the walk works the same on remote Hosts.
It is bounded: depth, directories listed and paths yielded are all capped,
and it yields to the event loop regularly, so it can be cancelled.

Symlinks are skipped, like ``rg`` without ``--follow``. With
``follow_symlinks`` their targets are listed; the Host doesn't expose inodes,
so a link loop is cut by the depth and directory caps rather than detected.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from pathspec import GitIgnoreSpec

from kelpye.interfaces.hosts.host import DirEntry, FileKind, FileTooLarge, Host, HostError

IGNORE_FILES = (".gitignore", ".ignore")
MAX_IGNORE_FILE = 1 << 20
YIELD_EVERY = 256


@dataclass(frozen=True, slots=True)
class WalkLimits:
    max_depth: int = 32
    max_dirs: int = 50_000
    max_results: int = 10_000


@dataclass(frozen=True, slots=True)
class _Ignore:
    base: PurePosixPath  # relative to the walk's root; "." for the root itself
    spec: GitIgnoreSpec


def is_ignored(rel: PurePosixPath, is_dir: bool, ignores: Sequence[_Ignore]) -> bool:
    """Git's rule: the last pattern that matches decides, and deeper ignore
    files come later than shallower ones."""
    decision: bool | None = None
    for ignore in ignores:
        if ignore.base != PurePosixPath(".") and not rel.is_relative_to(ignore.base):
            continue
        sub = rel if ignore.base == PurePosixPath(".") else rel.relative_to(ignore.base)
        result = ignore.spec.check_file(str(sub) + ("/" if is_dir else "")).include
        if result is not None:
            decision = result
    return bool(decision)


async def _load_ignores(host: Host, directory: PurePosixPath, names: set[str],
                        rel: PurePosixPath) -> list[_Ignore]:
    out = []
    for name in IGNORE_FILES:
        if name not in names:
            continue
        try:
            data, _ = await host.read(directory / name, max_bytes=MAX_IGNORE_FILE)
        except (FileTooLarge, HostError, OSError):
            continue
        lines = data.decode("utf-8", errors="replace").splitlines()
        try:
            out.append(_Ignore(rel, GitIgnoreSpec.from_lines(lines)))
        except ValueError:  # pathspec rejects some malformed patterns
            continue
    return out


async def _visible(host: Host, root: PurePosixPath, rel_dir: PurePosixPath, entries: Sequence[DirEntry],
                   ignores: Sequence[_Ignore], hidden: bool, follow_symlinks: bool,
                   ) -> AsyncGenerator[tuple[PurePosixPath, FileKind]]:
    """The files and directories among ``entries`` of ``root / rel_dir`` that
    are listed, by their paths relative to ``root``."""
    for seen, entry in enumerate(entries, 1):
        if seen % YIELD_EVERY == 0:
            await asyncio.sleep(0)
        name = entry.name
        if name == ".git" or (not hidden and name.startswith(".")):
            continue
        if name in ("", ".", "..") or "/" in name or "\0" in name:
            continue
        rel = rel_dir / name
        kind = entry.stat.kind
        if kind == FileKind.SYMLINK:
            if not follow_symlinks:
                continue
            try:
                kind = (await host.stat(root / rel)).kind
            except (HostError, OSError):
                continue
        if kind in (FileKind.FILE, FileKind.DIRECTORY) and not is_ignored(rel, kind == FileKind.DIRECTORY, ignores):
            yield rel, kind


async def _repository(host: Host, directory: PurePosixPath) -> PurePosixPath:
    """The Git repository's root ``directory`` lies in, else ``directory``."""
    for top in (directory, *directory.parents):
        try:
            await host.stat(top / ".git")
            return top
        except (HostError, OSError):
            continue
    return directory


async def children(host: Host, directory: PurePosixPath, *, hidden: bool = False,
                   follow_symlinks: bool = False) -> list[tuple[PurePosixPath, FileKind]]:
    """The files and directories in ``directory`` itself, by path, in name
    order, less those its own ignore files, or its repository's above it,
    ignore. Raises what ``Host.list_dir`` does."""
    entries = sorted(await host.list_dir(directory), key=lambda e: e.name)
    top = await _repository(host, directory)
    here = directory.relative_to(top)
    ignores: list[_Ignore] = []
    for rel in reversed((here, *here.parents) if here != PurePosixPath(".") else (here,)):
        names = {e.name for e in entries} if rel == here else set(IGNORE_FILES)
        ignores += await _load_ignores(host, top / rel, names, rel)
    if here != PurePosixPath(".") and is_ignored(here, True, ignores):
        ignores = []  # asked for by name: what is in an ignored directory is wanted
    return [(top / rel, kind) async for rel, kind in
            _visible(host, top, here, entries, ignores, hidden, follow_symlinks)]


async def walk(
    host: Host,
    root: PurePosixPath,
    *,
    hidden: bool = False,
    follow_symlinks: bool = False,
    limits: WalkLimits = WalkLimits(),
) -> AsyncGenerator[PurePosixPath]:
    """Regular files under ``root``, as paths relative to it, depth first in
    name order. Unreadable directories are skipped. Names starting with
    ``.`` are skipped unless ``hidden``.
    """
    # (relative dir, depth, ignore specs in effect)
    stack: list[tuple[PurePosixPath, int, tuple[_Ignore, ...]]] = [(PurePosixPath("."), 0, ())]
    dirs = results = 0
    while stack and dirs < limits.max_dirs:
        rel_dir, depth, inherited = stack.pop()
        directory = root if rel_dir == PurePosixPath(".") else root / rel_dir
        try:
            entries = await host.list_dir(directory)
        except (HostError, OSError):
            continue
        dirs += 1
        entries = sorted(entries, key=lambda e: e.name)
        ignores = inherited + tuple(await _load_ignores(host, directory, {e.name for e in entries}, rel_dir))
        subdirs: list[PurePosixPath] = []
        async for rel, kind in _visible(host, root, rel_dir, entries, ignores, hidden, follow_symlinks):
            if kind == FileKind.DIRECTORY:
                if depth + 1 < limits.max_depth:
                    subdirs.append(rel)
                continue
            yield rel
            results += 1
            if results >= limits.max_results:
                return
        stack.extend((d, depth + 1, ignores) for d in reversed(subdirs))
