"""Go to a definition, declaration, type definition or implementation:
every Provider's locations, deduplicated by (location, start); one is
jumped to, several open the matching picker with them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.view import View, ViewId
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, entry_row, go_to
from kelpye_core_plugins.lang.implementations.why import Asked, NothingFound, why
from kelpye_core_plugins.lang.interfaces import provider_tag
from kelpye_core_plugins.lang.interfaces.requests import Navigation

MAX_READ = 4 * 1024 * 1024
"""The largest unopened file read for the text of a location's line."""
MAX_TEXT = 200


@dataclass(frozen=True, slots=True)
class Target:
    location: Location
    range: Range
    provider: ProviderRef


async def targets(api: PluginApi, request: Navigation) -> tuple[list[Target], Asked]:
    """Every Provider's locations in rank order, each (location, start)
    once, and who was asked."""
    with api.span("lang.navigation", request=Label(request.name)) as span:
        async with api.ask(request) as asking:
            answers = await asking.collect()
            asked = Asked.of(asking)
        seen: set[tuple[Location, Position]] = set()
        out: list[Target] = []
        for answer in answers:
            for loc in answer.value:
                key = (loc.location, loc.range.start)
                if key not in seen:
                    seen.add(key)
                    out.append(Target(loc.location, loc.range, answer.provider))
        span.set("targets", len(out))
        return out, asked


def ask_at(kind: type[Navigation], view: View) -> Navigation:
    return kind(buffer=view.buffer, position=view.selections.main.head)


# A one-slot hand-over from a command to the picker it opens with the
# targets it already has, so the picker needn't ask again.
_primed: tuple[ViewId, type[Navigation], int, Position, list[Target]] | None = None


def prime(view: View, kind: type[Navigation], found: list[Target]) -> None:
    global _primed
    _primed = (view.id, kind, view.buffer.version, view.selections.main.head, found)


def take(view: View, kind: type[Navigation]) -> list[Target] | None:
    global _primed
    primed, _primed = _primed, None
    if primed is None or primed[:4] != (view.id, kind, view.buffer.version, view.selections.main.head):
        return None
    return primed[4]


async def jump(api: PluginApi, view: View, target: Target) -> None:
    if view.buffer.location == target.location:
        buffer = view.buffer
    else:
        buffer = await api.buffers.open(target.location, context=view.buffer)
    if view.buffer is not buffer:
        view.show(buffer)
    go_to(view, target.range.start.line, target.range.start.col)


def shown_path(location: Location, root: PurePosixPath | None) -> str:
    if root is not None and location.path.is_relative_to(root):
        return str(location.path.relative_to(root))
    return str(location.path)


class LineTexts:
    """The text of locations' lines: an open Buffer's, else the file's,
    each file read at most once."""

    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._files: dict[Location, list[str]] = {}

    async def line(self, location: Location, line: int) -> str:
        buffer = self._api.buffers.find(location)
        if buffer is not None:
            text = buffer.text
            return text.line(line) if 0 <= line < text.line_count else ""
        lines = self._files.get(location)
        if lines is None:
            try:
                host = await self._api.host(location.host)
                data, _ = await host.read(location.path, max_bytes=MAX_READ)
                lines = data.decode("utf-8", "replace").split("\n")
            except Exception:  # noqa: BLE001 (a location's text is decoration; an unreadable file shows none)
                lines = []
            self._files[location] = lines
        return lines[line] if 0 <= line < len(lines) else ""


async def entries(api: PluginApi, found: Sequence[Target], root: PurePosixPath | None) -> list[Entry[Target]]:
    """``path:line: text`` with ``[provider]`` as detail."""
    texts = LineTexts(api)
    out = []
    for t in found:
        line, col = t.range.start.line, t.range.start.col
        text = (await texts.line(t.location, line)).strip()[:MAX_TEXT]
        out.append(Entry(f"{shown_path(t.location, root)}:{line + 1}: {text}", t, detail=provider_tag(t.provider),
                         location=t.location, line=line, col=col, text=text))
    return out


async def go(api: PluginApi, ctx: CommandContext, kind: type[Navigation], open_picker: Any) -> Any:
    """What ``lang-definition-goto`` and its kin do. ``open_picker(ctx)`` opens
    the picker for ``kind``. Unattended, returns the entries' rows, or
    ``Why.row`` when there are none."""
    view = ctx.view
    found, asked = await targets(api, ask_at(kind, view))
    if not found:
        explained = await why(api, view.buffer, kind, asked)
        if ctx.unattended:
            return explained.row()
        ctx.notify(explained.message())
        return None
    if ctx.unattended:
        return [entry_row(e) for e in await entries(api, found, None)]
    if len(found) == 1:
        await jump(api, view, found[0])
        return None
    prime(view, kind, found)
    return await open_picker(ctx)


async def find(kind: type[Navigation], ctx: FindContext) -> list[Entry[Target]]:
    """A locations picker's entries: those primed by its command, else
    asked; NothingFound when there are none."""
    view = ctx.need_view()
    found = take(view, kind)
    if found is None:
        found, asked = await targets(ctx.api, ask_at(kind, view))
        if not found:
            raise NothingFound(await why(ctx.api, view.buffer, kind, asked))
    return await entries(ctx.api, found, ctx.root)

