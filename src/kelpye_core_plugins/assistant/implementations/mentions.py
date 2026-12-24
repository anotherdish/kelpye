"""``@`` mentions: finding them in what the user writes, resolving them to
files, and completing them as they are typed.

A mention is ``@path``, or ``@"a path"`` with spaces, at the start of a word,
optionally with lines (``#L10``, ``#L10-20``). It is one only if the file or
directory exists, so ``@dataclass`` stays text. Paths are relative to the
Client's Current Workspace, else to the Thread's directory."""

from __future__ import annotations

import asyncio
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, HostError
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.content import Mention
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.assistant.implementations.buffer import Assistant
from kelpye_core_plugins.assistant.implementations.tokens import MAX_MENTIONS, Token, tokens
from kelpye_core_plugins.assistant.interfaces import ASSISTANT
from kelpye_core_plugins.completion.interfaces.matching import best
from kelpye_core_plugins.findandpick.interfaces.files import FileIndex
from kelpye_core_plugins.lang.interfaces.requests import CompletionItem, CompletionList, Completions, ItemKind

MAX_ITEMS = 200
RESOLVE_SECONDS = 2.0

_TYPING = re.compile(r'(?:^|(?<=[\s(\[{<]))@(?:"(?P<quoted>[^"\n]*)|(?P<bare>[^\s"]*))$')
"""The mention being typed, before the cursor."""


def root_of(client: ClientContext | None, cwd: Location) -> Location:
    """Where relative paths start for ``client``, in a Thread working in ``cwd``."""
    workspace = client.workspace if client is not None else None
    return workspace.root if workspace is not None else cwd


async def locate(api: PluginApi, path: str, root: Location) -> Location | None:
    """The file or directory ``path`` names from ``root``, on ``root``'s Host, if it exists. One open under its
    real path is that Buffer's."""
    try:
        location = Location(root.host, PurePosixPath("/" + posixpath.normpath(root.path / path).lstrip("/")))
    except ValueError:
        return None
    if api.buffers.find(location) is not None:
        return location
    try:
        host = await api.host(root.host)
        if (await host.stat(location.path)).kind not in (FileKind.FILE, FileKind.DIRECTORY):
            return None
        real = Location(root.host, await host.realpath(location.path))
    except (OSError, HostError, ValueError):
        return None
    return real if api.buffers.find(real) is not None else location


async def resolve(api: PluginApi, text: str, root: Location,
                  known: Mapping[str, Location] = {}) -> tuple[tuple[Token, Location], ...]:
    """The mentions in ``text``, at most ``MAX_MENTIONS``. ``known`` holds paths already resolved, which keep
    their Location."""
    async def one(readings: tuple[Token, ...]) -> tuple[Token, Location] | None:
        for t in readings:
            location = known.get(t.path) or await locate(api, t.path, root)
            if location is not None:
                return t, location
        return None

    async def timed(readings: tuple[Token, ...]) -> tuple[Token, Location] | None:
        try:
            async with asyncio.timeout(RESOLVE_SECONDS):
                return await one(readings)
        except TimeoutError:
            return None

    with api.span("assistant.mentions"):
        found = await asyncio.gather(*(timed(r) for r in tokens(text)))
    return tuple(f for f in found if f is not None)[:MAX_MENTIONS]


def mentions(found: tuple[tuple[Token, Location], ...]) -> tuple[Mention, ...]:
    return tuple(Mention(t.start, t.end, location, t.lines) for t, location in found)


def absolute(text: str, found: Sequence[Mention], host: HostId) -> str:
    """``text`` with the paths it mentions on ``host`` written in full, for an agent that reads them itself."""
    for m in sorted(found, key=lambda m: m.start, reverse=True):
        if m.location.host == host:
            path = str(m.location.path)
            path = f'"{path}"' if any(c.isspace() for c in path) else path
            lines = f"#L{m.lines.first}-{m.lines.last}" if m.lines is not None else ""
            text = f"{text[:m.start]}@{path}{lines}{text[m.end:]}"
    return text


def typist(api: PluginApi, buffer: Buffer, at: Position) -> ClientContext | None:
    """The Client whose user types in ``buffer`` at ``at``, if one does."""
    return next((c for c in api.clients() for v in c.layout.views()
                 if v.buffer.id == buffer.id and LIVE_INPUT in v.types and v.selections.main.head == at), None)


@dataclass(frozen=True, slots=True)
class _Typed:
    """The path typed so far, which starts at ``start`` in the Buffer."""

    path: str
    start: Position
    quoted: bool


def _typed(line: str, position: Position, start: Position) -> _Typed | None:
    """The mention ending at ``position``, in an input starting at ``start``."""
    if position < start:
        return None
    lead = start.col if start.line == position.line else 0
    m = _TYPING.search(line[lead:position.col])
    if m is None:
        return None
    quoted = m["quoted"] is not None
    path = m["quoted"] if quoted else m["bare"]
    return _Typed(path, Position(position.line, position.col - len(path)), quoted)


def register(api: PluginApi, assistant: Assistant) -> None:
    async def files(request: Completions) -> CompletionList | None:
        """Files of the Workspace, for the mention at the cursor of a View the user types in. Nobody else's
        question is answered: an agent may ask for completions, but not list files with them."""
        b = request.buffer
        at = request.position
        tv = assistant.of(b)
        client = typist(api, b, at)
        if tv is None or tv.transcript is None or client is None:
            return None
        typed = _typed(b.text.line(at.line), at, tv.transcript.input_start())
        if typed is None or "#L" in typed.path or typed.path.startswith(("/", "../")):
            return None
        try:
            listing = await api.service(FileIndex).files(root_of(client, tv.info.cwd))
        except (OSError, HostError, ValueError):
            return None
        if not typed.path.endswith("/") and typed.path in listing.paths:
            return CompletionList(())  # it names a file already: RET sends
        found = await asyncio.to_thread(best, typed.path, listing.paths, MAX_ITEMS + 1)
        where = Range(typed.start, at)
        return CompletionList(tuple(
            CompletionItem(label=p, edit=TextEdit(where, _written(p, quoted=typed.quoted)), sort_text=f"{n:04}",
                           kind=ItemKind.FOLDER if p.endswith("/") else ItemKind.FILE)
            for n, p in enumerate(p for p in found if p != typed.path)), incomplete=True)

    api.in_scope(ASSISTANT).add_provider("mentions", Completions.answered_by(files))


def _written(path: str, *, quoted: bool) -> str:
    """``path`` as it goes after ``@`` (and the quote already typed, if ``quoted``)."""
    if quoted:
        return path + ('"' if not path.endswith("/") else "")
    return f'"{path}"' if any(c.isspace() for c in path) else path


__all__ = ["absolute", "locate", "mentions", "register", "resolve", "root_of", "typist"]
