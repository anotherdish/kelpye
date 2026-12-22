"""Implements ``FileIndex`` with ``find_files``: one listing per root at a
time, the ``MAX_ROOTS`` last used kept. Browsing keeps nothing."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import OrderedDict
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import too_broad
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.findandpick.implementations.search import SearchOptions, clean, find_files, search_options
from kelpye_core_plugins.findandpick.implementations.walk import children
from kelpye_core_plugins.findandpick.interfaces import FindContext
from kelpye_core_plugins.findandpick.interfaces.files import FileIndex, FileListing, Found

MAX_FILES = 50_000
MAX_ROOTS = 8
FRESH_SECONDS = 10.0
FIRST_SECONDS = 1.0
"""How long the first listing of a root is waited for."""


@dataclass(eq=False, slots=True)
class _Root:
    listing: FileListing | None = None
    at: float = 0.0
    found: list[str] = field(default_factory=list)  # by the listing running now
    running: asyncio.Event | None = None  # set when it ends


def with_directories(files: Iterable[str]) -> tuple[str, ...]:
    """``files`` and the directories holding them, the shallowest first."""
    out: set[str] = set()
    for f in files:
        out.add(f)
        while (cut := f.rstrip("/").rfind("/")) >= 0 and (f := f[:cut + 1]) not in out:
            out.add(f)
    return tuple(sorted(out, key=lambda p: (p.rstrip("/").count("/"), p)))


class Files(FileIndex):
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.roots: OrderedDict[Location, _Root] = OrderedDict()

    async def files(self, root: Location) -> FileListing:
        host = await self.api.host(root.host)
        if too_broad(root.path, host.home):
            raise ValueError(f"{root.path} is too broad to list")
        r = self.roots.setdefault(root, _Root())
        self.roots.move_to_end(root)
        while len(self.roots) > MAX_ROOTS:
            self.roots.popitem(last=False)
        if r.running is None and (r.listing is None or time.monotonic() - r.at > FRESH_SECONDS):
            r.found, r.running = [], asyncio.Event()
            self.api.spawn_task(self._list(root, r, r.running), name=f"list files {root.path.name}")
        if r.listing is None and r.running is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(r.running.wait(), FIRST_SECONDS)
        return r.listing or FileListing(root, with_directories(r.found), complete=False)

    async def browse(self, ctx: FindContext) -> AsyncGenerator[Found]:
        seen: set[PurePosixPath] = set()
        for path, kind in await children(ctx.host, ctx.root, hidden=ctx.options.hidden,
                                         follow_symlinks=ctx.options.follow_symlinks):
            seen.add(path)
            directory = kind is FileKind.DIRECTORY
            yield Found(clean(path.name) + ("/" if directory else ""), path, directory)
        if too_broad(ctx.root, ctx.host.home):
            return
        async with contextlib.aclosing(find_files(ctx.host, ctx.root, search_options(ctx.options),
                                                  report=ctx.report)) as hits:
            async for hit in hits:
                if hit.path is None:
                    yield Found(hit.label, None, False)
                    continue
                if hit.path in seen:
                    continue
                above = hit.path.relative_to(ctx.root).parents
                for rel in reversed(above[:-1]):  # but ``.``
                    if (ctx.root / rel) not in seen:
                        seen.add(ctx.root / rel)
                        yield Found(clean(str(rel)) + "/", ctx.root / rel, True)
                yield Found(hit.label, hit.path, False)

    async def _list(self, root: Location, r: _Root, done: asyncio.Event) -> None:
        try:
            with self.api.span("findandpick.index") as span:
                host = await self.api.host(root.host)
                options = SearchOptions(hidden=True, max_results=MAX_FILES,
                                        trusted=self.api.workspaces.trust_of(root) is not None)
                async with contextlib.aclosing(find_files(host, root.path, options)) as hits:
                    async for hit in hits:
                        if hit.path is None:
                            continue
                        name = str(hit.path.relative_to(root.path))
                        if clean(name) == name and '"' not in name:
                            r.found.append(name)
                span.set("files", len(r.found))
                paths = await asyncio.to_thread(with_directories, r.found)
            r.listing = FileListing(root, paths, complete=len(r.found) < MAX_FILES)
        finally:
            r.at = time.monotonic()
            r.running = None
            done.set()


__all__ = ["Files", "with_directories"]
