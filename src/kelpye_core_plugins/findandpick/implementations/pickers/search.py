"""Pickers over files under the root: files, live-grep and grep-word. They
start in the Effective Workspace of the Buffer they are opened from, and
``M-w`` switches between it and the Current Workspace."""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye_core_plugins.findandpick.interfaces import (
    ANY_STATE,
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    Reroot,
    SearchStart,
    keys_field,
)
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.findandpick.implementations.search import Hit, find_files, grep, search_options

type GrepKey = tuple[str, int, int]
"""(label, line, col): equal for the same match from two searches."""

_WORD = re.compile(r"\w+")


def grep_entry(host: HostId, hit: Hit) -> Entry[GrepKey]:
    """``path:line:col: text``, with the matches as positions in that label."""
    line, col = hit.line or 0, hit.col or 0
    prefix = f"{hit.label}:{line + 1}:{col + 1}: "
    positions = tuple(p for s, e in hit.matches for p in range(len(prefix) + s, len(prefix) + e))
    return Entry(prefix + hit.text, (hit.label, line, col),
                 location=Location(host, hit.path) if hit.path is not None else None,
                 line=line, col=col, positions=positions, text=hit.text)


def grep_preview(entry: Entry[Any]) -> Preview | None:
    """The file at the line, with the matches the label's positions mark."""
    if entry.location is None or entry.line is None:
        return None
    offset = len(entry.label) - len(entry.text)
    matches: list[Range] = []
    for p in entry.positions:
        col = p - offset
        if matches and matches[-1].end.col == col:
            matches[-1] = Range(matches[-1].start, Position(entry.line, col + 1))
        elif col >= 0:
            matches.append(Range(Position(entry.line, col), Position(entry.line, col + 1)))
    return Preview(location=entry.location, line=entry.line, matches=tuple(matches))


SWITCH = "workspace-switch"


@dataclass(frozen=True)
class SearchConfig(PickerConfig):
    keys: KeyTable = keys_field({ANY_STATE: {"M-w": SWITCH}})  # noqa: RUF009 - a field()


class WorkspaceSearch[T](Picker[T]):
    """A search of the Effective Workspace that can switch to the Current one and back."""

    show_root: ClassVar[bool] = True
    starts_at: ClassVar[SearchStart] = SearchStart.EFFECTIVE
    Config: ClassVar[type[PickerConfig]] = SearchConfig

    async def act(self, action: str, entries: Sequence[Entry[T]], ctx: FindContext) -> bool | Reroot:
        if action == SWITCH:
            return Reroot(other_root(ctx))
        return await super().act(action, entries, ctx)


def other_root(ctx: FindContext) -> Location:
    """The root to switch to: the Effective Workspace's, or the Current one's
    when that is where ``ctx`` searches. ValueError if there is no other."""
    here = Location(ctx.host.id, ctx.root)
    for workspace in (ctx.effective, ctx.workspace):
        if workspace is not None and workspace.root != here:
            return workspace.root
    if ctx.effective is None:
        raise ValueError("no other Workspace to search: this Buffer has none")
    if ctx.workspace is None:
        raise ValueError("no other Workspace to search: there is no Current Workspace")
    raise ValueError("no other Workspace to search: this Buffer's is the Current Workspace")


class FilesPicker(WorkspaceSearch[str]):
    """Files under the root, as ``rg --files`` lists them (honouring
    ``.gitignore``), else ``git ls-files`` in a trusted Workspace, else a walk.
    Accepting a query no file matches opens it as a new file."""

    name: ClassVar[str] = "findandpick-files"
    short: ClassVar[str] = "files"
    description: ClassVar[str] = "Files in this Buffer's Workspace; M-w switches to the Current one and back"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        hits = find_files(ctx.host, ctx.root, search_options(ctx.options), report=ctx.report)
        async with contextlib.aclosing(hits) as it:
            async for hit in it:
                location = Location(ctx.host.id, hit.path) if hit.path is not None else None
                yield Entry(hit.label, hit.label, location=location)

    async def act_on_query(self, query: str, ctx: FindContext) -> bool:
        """No file matches: open ``query`` as a new file under the root, created when saved."""
        path = ctx.root / query.strip()
        if not query.strip() or ".." in path.parts or not path.is_relative_to(ctx.root):
            return False
        ctx.need_view().show(await ctx.api.buffers.open(Location(ctx.host.id, path), context=self.open_context(ctx)))
        return True


class LiveGrepPicker(WorkspaceSearch[GrepKey]):
    """Lines matching the query, searched again as it changes. Case is
    smart (``rg --smart-case``) unless ``findandpick.rg_args`` says otherwise."""

    name: ClassVar[str] = "findandpick-live-grep"
    short: ClassVar[str] = "live-grep"
    description: ClassVar[str] = "Search file contents as you type (rg regex); M-w switches Workspace"
    live: ClassVar[bool] = True

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[GrepKey]]:
        opts = search_options(ctx.options, first=("--smart-case",))
        async with contextlib.aclosing(grep(ctx.host, ctx.root, query, opts, report=ctx.report)) as it:
            async for hit in it:
                yield grep_entry(ctx.host.id, hit)

    def preview(self, entry: Entry[GrepKey], ctx: FindContext) -> Preview | None:
        return grep_preview(entry)


class GrepWordPicker(WorkspaceSearch[GrepKey]):
    """Every occurrence of the word under the cursor, as a whole word with
    its exact case, narrowed by fuzzy matching as you type."""

    name: ClassVar[str] = "findandpick-grep-word"
    short: ClassVar[str] = "grep-word"
    description: ClassVar[str] = "Search file contents for the word under the cursor; M-w switches Workspace"

    def available(self, ctx: FindContext) -> bool:
        return word_at_cursor(ctx) is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[GrepKey]]:
        word = word_at_cursor(ctx)
        if word is None:
            raise ValueError("no word under the cursor")
        opts = search_options(ctx.options, first=("--case-sensitive", "--fixed-strings", "--word-regexp"))
        async with contextlib.aclosing(grep(ctx.host, ctx.root, word, opts, report=ctx.report)) as it:
            async for hit in it:
                yield grep_entry(ctx.host.id, hit)

    def preview(self, entry: Entry[GrepKey], ctx: FindContext) -> Preview | None:
        return grep_preview(entry)


def word_at_cursor(ctx: FindContext) -> str | None:
    """The word (``\\w+``) at or just before the cursor of ``ctx.view``;
    None without a View."""
    if ctx.view is None:
        return None
    head = ctx.view.selections.main.head
    line = ctx.view.buffer.text.line(head.line)
    for m in _WORD.finditer(line):
        if m.start() <= head.col <= m.end():
            return m.group()
    return None
