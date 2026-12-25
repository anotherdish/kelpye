"""Turning a Selector into a place: where (``Resolver.where``, which checks
the file policy and opens nothing) and then what (``Resolver.resolve``,
which may open the file and asks language servers or the terminal).

Paths resolve against the target View's Workspace on its Host. Under
``annotations.agent_files`` a path that isn't an open Buffer must be a
file inside that Workspace, checked lexically and again after following
links (``Host.realpath``), so ``..``, another Host or a link out of the
Workspace is refused before anything is opened.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.selection import map_position
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.implementations.files import current_of
from kelpye_core_plugins.annotations.interfaces import AGENT_FILES, FileScope
from kelpye_core_plugins.annotations.interfaces.models import (
    DirectorySelector,
    FileSelector,
    QuoteSelector,
    RangeSelector,
    Selector,
    SymbolSelector,
    TerminalCommandSelector,
)
from kelpye_core_plugins.annotations.interfaces.service import Resolved, Stale, StaleReason
from kelpye_core_plugins.lang.interfaces.requests import Symbol, Symbols, WorkspaceSymbols
from kelpye_core_plugins.terminal.interfaces import TERMINAL, CommandOutput

MAX_NEARBY = 5


@dataclass(frozen=True, slots=True)
class Where:
    """A Selector's target before resolving: an open ``buffer``, or a
    ``location`` the policy allows opening (a directory for a directory)."""

    buffer: Buffer | None = None
    location: Location | None = None


def map_range(r: Range, batches: Sequence[Sequence[TextEdit]]) -> Range:
    start, end = r.start, r.end
    for batch in batches:
        start, end = map_position(start, batch), map_position(end, batch)
    return Range(start, max(start, end))


def at_version(buffer: Buffer, r: Range, version: int) -> Range | None:
    """``r``, made against ``version``, against ``buffer``'s current text;
    None when the edits since can't be had."""
    if version == buffer.version:
        return r
    batches = buffer.edits_since(version) if version < buffer.version else None
    return None if batches is None else map_range(r, batches)


def first_line(text: Text) -> Range:
    return Range(Position(0, 0), Position(0, len(text.line(0))))


def _dotted(symbols: Sequence[Symbol], prefix: str = "") -> Iterator[tuple[str, Symbol]]:
    for s in symbols:
        name = f"{prefix}{s.name}"
        yield name, s
        yield from _dotted(s.children, f"{name}.")


def quote_offsets(text: str, q: QuoteSelector) -> list[int]:
    """Where ``q.exact`` starts in ``text`` with ``q.prefix`` just before
    and ``q.suffix`` just after."""
    found: list[int] = []
    i = text.find(q.exact)
    while i >= 0:
        end = i + len(q.exact)
        if text[max(0, i - len(q.prefix)):i] == q.prefix and text[end:end + len(q.suffix)] == q.suffix:
            found.append(i)
        i = text.find(q.exact, i + 1)
    return found


class Resolver:
    def __init__(self, api: PluginApi) -> None:
        self.api = api

    # --- where ------------------------------------------------------------------------

    async def where(self, selector: Selector, view: View | None, also: Workspace | None = None) -> Where | Stale:
        """The target of ``selector``, the policy checked; opens nothing. Files
        lie in the Current Workspace, or in ``also``."""
        match selector:
            case TerminalCommandSelector(terminal=name):
                b = self.api.buffers.named(name) if name is not None else view.buffer if view is not None else None
                if b is None or not b.type.is_a(TERMINAL):
                    what = f"no terminal named {name!r:.80}" if name is not None else "the target View isn't a terminal"
                    return Stale(StaleReason.NOT_FOUND, f"{what}; name one with terminal")
                return Where(buffer=b)
            case DirectorySelector(path=path):
                return await self._location(path, view, also, directory=True)
            case FileSelector(path=path):
                return await self._location(path, view, also)
            case SymbolSelector() | QuoteSelector() | RangeSelector():
                if selector.buffer is not None:
                    b = self.api.buffers.named(selector.buffer)
                    if b is None:
                        return Stale(StaleReason.NOT_FOUND, f"no Buffer named {selector.buffer!r:.80}")
                    if b.type.is_a(PROMPT):
                        return Stale(StaleReason.REFUSED, "a prompt's input can't be annotated")
                    return Where(buffer=b)
                assert selector.path is not None
                return await self._location(selector.path, view, also, symbols=isinstance(selector, SymbolSelector))

    async def _location(self, text: str, view: View | None, also: Workspace | None, *, directory: bool = False,
                        symbols: bool = False) -> Where | Stale:
        path = PurePosixPath(text)
        if ".." in path.parts:
            return Stale(StaleReason.REFUSED, "paths may not contain '..'")
        workspace = current_of(self.api, view)
        within = [w.root for w in (workspace, also) if w is not None]
        if path.is_absolute():
            # A session's own files first: it runs on its Workspace's Host, wherever the Current one is.
            hosts = dict.fromkeys(w.root.host for w in (also, workspace) if w is not None) \
                or [view.buffer.directory.host if view else LOCAL]
            named = [Location(h, path) for h in hosts]
            location = next((n for n in named if any(n.is_within(r) for r in within)), named[-1])
        elif workspace is None:
            return Stale(StaleReason.REFUSED, "a relative path needs a Current Workspace, and there is none")
        else:
            location = Location(workspace.root.host, workspace.root.path / path)
        if not directory and (b := self.api.buffers.find(location)) is not None:
            return Where(buffer=b)
        if not directory and self.api.settings.get(AGENT_FILES) is FileScope.OPEN_BUFFERS:
            return Stale(StaleReason.REFUSED, f"{text:.200} isn't open (annotations.agent_files is open-buffers)")
        roots = [r for r in within if location.is_within(r)]
        if not roots:
            return Stale(StaleReason.REFUSED, f"{text:.200} is outside the Workspace: the user can open it, or make "
                                              "its Workspace their Current one")
        try:
            host = await self.api.host(location.host)
            real = await host.realpath(location.path)
            if not any([real.is_relative_to(await host.realpath(r.path)) for r in roots]):
                return Stale(StaleReason.REFUSED, f"{text:.200} leads outside the Workspace")
            kind = (await host.stat(real)).kind
        except FileNotFoundError:
            return Stale(StaleReason.NOT_FOUND, f"no such file: {text:.200}")
        except (OSError, HostError) as e:
            return Stale(StaleReason.NOT_FOUND, f"{text:.200}: {type(e).__name__}")
        if directory and kind is not FileKind.DIRECTORY:
            return Stale(StaleReason.NOT_FOUND, f"{text:.200} isn't a directory")
        if not directory and kind is not FileKind.FILE and not (symbols and kind is FileKind.DIRECTORY):
            return Stale(StaleReason.NOT_FOUND, f"{text:.200} isn't a file")
        return Where(location=location)

    # --- resolve ----------------------------------------------------------------------

    async def resolve(self, selector: Selector, where: Where, opened: list[Buffer] | None = None) -> Resolved | Stale:
        """Find ``selector`` at ``where``, opening its file if needed (each
        Buffer opened is added to ``opened``)."""
        with self.api.span("annotations.resolve", kind=Label(selector.kind)):
            if isinstance(selector, DirectorySelector):
                return Resolved(where.location, None, None, 0)
            buffer = where.buffer
            if buffer is None:
                assert where.location is not None
                try:
                    buffer = await self.api.buffers.open(where.location, create=False)
                except IsADirectoryError:
                    if isinstance(selector, SymbolSelector):
                        return await self._workspace_symbol(selector, where.location, opened)
                    return Stale(StaleReason.NOT_FOUND, "it is a directory")
                except (OSError, HostError) as e:
                    return Stale(StaleReason.NOT_FOUND, f"couldn't open it: {type(e).__name__}")
                if opened is not None:
                    opened.append(buffer)
            match selector:
                case FileSelector():
                    return Resolved(buffer.location, buffer.id, first_line(buffer.text), buffer.version)
                case RangeSelector():
                    return self._range(selector, buffer)
                case QuoteSelector():
                    return self._quote(selector, buffer)
                case SymbolSelector():
                    return await self._symbol(selector, buffer)
                case TerminalCommandSelector():
                    return await self._command(selector, buffer)
            raise AssertionError(selector)

    def _range(self, s: RangeSelector, b: Buffer) -> Resolved | Stale:
        text = b.text
        end_line = s.end_line if s.end_line is not None else s.start_line
        if end_line > text.line_count:
            return Stale(StaleReason.NOT_FOUND, f"line {end_line} is past the end ({text.line_count} lines)")
        start = text.clamp(Position(s.start_line - 1, (s.start_col or 1) - 1))
        last = len(text.line(end_line - 1))
        end = text.clamp(Position(end_line - 1, s.end_col if s.end_col is not None else last))
        return Resolved(b.location, b.id, Range(start, max(start, end)), b.version)

    def _quote(self, s: QuoteSelector, b: Buffer) -> Resolved | Stale:
        text = b.text
        found = quote_offsets(str(text), s)
        if not found:
            return Stale(StaleReason.NOT_FOUND, "the quoted text isn't there")
        if len(found) > 1:
            return Stale(StaleReason.AMBIGUOUS, f"the quoted text is in {len(found)} places; add a prefix or suffix")
        start = text.position_at(found[0])
        return Resolved(b.location, b.id, Range(start, text.position_at(found[0] + len(s.exact))), b.version)

    async def _symbol(self, s: SymbolSelector, b: Buffer) -> Resolved | Stale:
        request = Symbols(buffer=b)
        async with self.api.ask(request) as asking:
            answers = await asking.collect()
            asked = bool(asking.providers)
        if not asked:
            return Stale(StaleReason.NO_PROVIDER, "nothing reports symbols for this Buffer (no language server?)")
        names: dict[str, list[Symbol]] = {}
        for answer in answers:
            for name, sym in _dotted(answer.value):
                if all(x.range != sym.range for x in names.get(name, ())):
                    names.setdefault(name, []).append(sym)
        found = names.get(s.symbol) or [x for n, xs in names.items() if n.endswith(f".{s.symbol}") for x in xs]
        if not found:
            near = difflib.get_close_matches(s.symbol, list(names), n=MAX_NEARBY)
            hint = f"; nearby: {', '.join(near)}" if near else ""
            return Stale(StaleReason.NOT_FOUND, f"no symbol {s.symbol}{hint}"[:400])
        if len(found) > 1:
            return Stale(StaleReason.AMBIGUOUS, f"{s.symbol} names {len(found)} symbols; give its dotted path")
        return Resolved(b.location, b.id, found[0].range, request.version)

    async def _workspace_symbol(self, s: SymbolSelector, directory: Location,
                                opened: list[Buffer] | None) -> Resolved | Stale:
        *parents, name = s.symbol.split(".")
        container = ".".join(parents)
        async with self.api.ask(WorkspaceSymbols(query=name, within=directory), at=directory) as asking:
            answers = await asking.collect()
            asked = bool(asking.providers)
        if not asked:
            return Stale(StaleReason.NO_PROVIDER, "nothing finds symbols in this directory (no language server?)")
        found = {(w.at.location, w.at.range): w for a in answers for w in a.value
                 if w.name == name and (not container or (w.container or "").endswith(container))
                 and w.at.location.path.is_relative_to(directory.path)}
        if len(found) != 1:
            why = StaleReason.NOT_FOUND if not found else StaleReason.AMBIGUOUS
            return Stale(why, f"{s.symbol} names {len(found)} symbols under the directory")
        [(location, _)] = found
        b = self.api.buffers.find(location)
        if b is None:  # a language server's answer: check it as any path is checked
            try:
                host = await self.api.host(location.host)
                if not (await host.realpath(location.path)).is_relative_to(await host.realpath(directory.path)):
                    return Stale(StaleReason.REFUSED, f"{s.symbol} is defined outside the directory")
                b = await self.api.buffers.open(location, create=False)
            except (OSError, HostError) as e:
                return Stale(StaleReason.NOT_FOUND, f"couldn't open its file: {type(e).__name__}")
            if opened is not None:
                opened.append(b)
        return await self._symbol(s, b)

    async def _command(self, s: TerminalCommandSelector, b: Buffer) -> Resolved | Stale:
        async with self.api.ask(CommandOutput(buffer=b, command=s.command)) as asking:
            first = await asking.first()
            asked = bool(asking.providers)
        if not asked:
            return Stale(StaleReason.NO_PROVIDER, "nothing answers for terminal commands here")
        if first is None:
            return Stale(StaleReason.NOT_FOUND, f"no command {s.command} in {b.name}")
        if first.value.range is None:
            return Stale(StaleReason.NOT_SHOWN, "its output isn't in the copy-mode text; enter copy mode to see it",
                         buffer=b.id)
        return Resolved(None, b.id, first.value.range, b.version)
