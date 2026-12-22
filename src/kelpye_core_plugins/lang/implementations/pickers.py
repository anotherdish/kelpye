"""lang's findandpick Pickers: locations (definitions ... references),
symbols, workspace symbols (live) and diagnostics. Every Entry names its
Provider in ``detail``. A Buffer's locations, symbols or diagnostics
finding none raise NothingFound, which says why.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any, ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.provider import ProviderRef
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.findandpick.interfaces import OPEN_ACTIONS, Entry, FindContext, Picker, Preview, Reroot, go_to
from kelpye_core_plugins.lang.implementations import navigation
from kelpye_core_plugins.lang.implementations.diagnostics import SEVERITY_NAME, first_line
from kelpye_core_plugins.lang.implementations.navigation import Target, shown_path
from kelpye_core_plugins.lang.implementations.why import Asked, NothingFound, why
from kelpye_core_plugins.lang.interfaces import (
    DECLARATIONS_PICKER,
    DEFINITIONS_PICKER,
    DIAGNOSTICS_PICKER,
    IMPLEMENTATIONS_PICKER,
    REFERENCES_PICKER,
    SYMBOLS_PICKER,
    TYPE_DEFINITIONS_PICKER,
    WORKSPACE_DIAGNOSTICS_PICKER,
    WORKSPACE_SYMBOLS_PICKER,
    provider_tag,
)
from kelpye_core_plugins.lang.interfaces.diagnostics import Shown, ShownDiagnostics
from kelpye_core_plugins.lang.interfaces.requests import (
    Declaration,
    Definition,
    Diagnostic,
    Diagnostics,
    Implementation,
    Navigation,
    References,
    Symbol,
    Symbols,
    TypeDefinition,
    WorkspaceDiagnostics,
    WorkspaceSymbols,
)

type Here = tuple[int, int]
"""A line and column in the picker's View's Buffer."""


class _Referred[T](Picker[T]):
    """Entries the View's Buffer refers to, from its Providers: a picked
    file lying in no Workspace adopts the Buffer's (``Buffers.open(context=)``)."""

    def open_context(self, ctx: FindContext) -> Buffer | None:
        return ctx.view.buffer if ctx.view is not None else None


class _InBuffer[T](_Referred[T]):
    """Entries in the View's own Buffer, which may have no Location: picked
    ones move its cursor."""

    def available(self, ctx: FindContext) -> bool:
        return ctx.view is not None

    def preview(self, entry: Entry[T], ctx: FindContext) -> Preview | None:
        if entry.location is not None and (ctx.view is None or entry.location != ctx.view.buffer.location):
            return Preview(location=entry.location, line=entry.line)
        return Preview(buffer=ctx.need_view().buffer, line=entry.line)

    async def act(self, action: str, entries: Sequence[Entry[T]], ctx: FindContext) -> bool | Reroot:
        view = ctx.need_view()
        if action == "default" and entries and all(e.location in (None, view.buffer.location) for e in entries):
            go_to(view, entries[-1].line, entries[-1].col)
            return False
        if action in OPEN_ACTIONS and any(e.location is None for e in entries):
            raise ValueError(f"{self.name} can only go to these here")
        return await super().act(action, entries, ctx)


# --- locations ------------------------------------------------------------------------


class LocationsPicker(_Referred[Target]):
    request: ClassVar[type[Navigation]]

    def available(self, ctx: FindContext) -> bool:
        return ctx.view is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Target]]:
        for entry in await navigation.find(self.request, ctx):
            yield entry


class DefinitionsPicker(LocationsPicker):
    name: ClassVar[str] = DEFINITIONS_PICKER
    short: ClassVar[str] = "definitions"
    description: ClassVar[str] = "Definitions of what is at the cursor"
    request: ClassVar[type[Navigation]] = Definition


class DeclarationsPicker(LocationsPicker):
    name: ClassVar[str] = DECLARATIONS_PICKER
    short: ClassVar[str] = "declarations"
    description: ClassVar[str] = "Declarations of what is at the cursor"
    request: ClassVar[type[Navigation]] = Declaration


class TypeDefinitionsPicker(LocationsPicker):
    name: ClassVar[str] = TYPE_DEFINITIONS_PICKER
    short: ClassVar[str] = "type-definitions"
    description: ClassVar[str] = "Type definitions of what is at the cursor"
    request: ClassVar[type[Navigation]] = TypeDefinition


class ImplementationsPicker(LocationsPicker):
    name: ClassVar[str] = IMPLEMENTATIONS_PICKER
    short: ClassVar[str] = "implementations"
    description: ClassVar[str] = "Implementations of what is at the cursor"
    request: ClassVar[type[Navigation]] = Implementation


class ReferencesPicker(LocationsPicker):
    name: ClassVar[str] = REFERENCES_PICKER
    short: ClassVar[str] = "references"
    description: ClassVar[str] = "References to what is at the cursor"
    request: ClassVar[type[Navigation]] = References


# --- symbols --------------------------------------------------------------------------


def flatten(symbols: Sequence[Symbol], prefix: str = "") -> Iterator[tuple[str, Symbol]]:
    """Each Symbol with its dotted path, parents first."""
    for s in symbols:
        path = f"{prefix}{s.name}"
        yield path, s
        yield from flatten(s.children, f"{path}.")


class SymbolsPicker(_InBuffer[Here]):
    name: ClassVar[str] = SYMBOLS_PICKER
    short: ClassVar[str] = "symbols"
    description: ClassVar[str] = "Symbols of the current Buffer"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Here]]:
        buffer = ctx.need_view().buffer
        async with ctx.api.ask(Symbols(buffer=buffer)) as asking:
            answers = await asking.collect()
            asked = Asked.of(asking)
        if not any(a.value for a in answers):
            raise NothingFound(await why(ctx.api, buffer, Symbols, asked))
        for answer in answers:
            for path, s in flatten(answer.value):
                at = s.name_range.start
                yield Entry(path, (at.line, at.col), detail=f"{s.kind} {provider_tag(answer.provider)}",
                            location=buffer.location, line=at.line, col=at.col, text=s.name)


class WorkspaceSymbolsPicker(_Referred[Location]):
    name: ClassVar[str] = WORKSPACE_SYMBOLS_PICKER
    short: ClassVar[str] = "workspace-symbols"
    description: ClassVar[str] = "Symbols across the project, as you type"
    live: ClassVar[bool] = True

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Location]]:
        within = Location(ctx.host.id, ctx.root)
        async with ctx.api.ask(WorkspaceSymbols(query=query, within=within), at=within) as asking:
            async for answer in asking:
                for s in answer.value:
                    at = s.at.range.start
                    where = f"{shown_path(s.at.location, ctx.root)}:{at.line + 1}"
                    label = f"{s.container}.{s.name}" if s.container else s.name
                    yield Entry(label, s.at.location, detail=f"{s.kind} {where} {provider_tag(answer.provider)}",
                                location=s.at.location, line=at.line, col=at.col, text=s.name)


# --- diagnostics ----------------------------------------------------------------------


def diagnostic_entry(d: Diagnostic, provider: ProviderRef, location: Location | None,
                     where: str) -> Entry[Here]:
    at = d.range.start
    origin = " ".join(x for x in (d.source, d.code) if x)
    return Entry(f"{where}{at.line + 1}:{at.col + 1}: {SEVERITY_NAME[d.severity]}: {first_line(d.message)}",
                 (at.line, at.col), detail=f"{provider_tag(provider)} {origin}".rstrip(),
                 location=location, line=at.line, col=at.col)


def shown_entries(shown: Sequence[Shown], buffer: Buffer, where: str = "") -> Iterator[Entry[Here]]:
    for s in shown:
        yield diagnostic_entry(s.diagnostic, s.provider, buffer.location, where)


class DiagnosticsPicker(_InBuffer[Here]):
    name: ClassVar[str] = DIAGNOSTICS_PICKER
    short: ClassVar[str] = "diagnostics"
    description: ClassVar[str] = "Diagnostics of the current Buffer"

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Here]]:
        buffer = ctx.need_view().buffer
        shown = ctx.api.service(ShownDiagnostics).current(buffer)
        if not shown:
            reporters = tuple(i.provider for i in ctx.api.describe_providers(Diagnostics, buffer) if i.rank is not None)
            raise NothingFound(await why(ctx.api, buffer, Diagnostics, Asked(reporters)))
        for entry in shown_entries(shown, buffer):
            yield entry


class WorkspaceDiagnosticsPicker(_InBuffer[Here]):
    """Open Buffers' shown diagnostics, then those Providers know for the
    project's other files."""

    name: ClassVar[str] = WORKSPACE_DIAGNOSTICS_PICKER
    short: ClassVar[str] = "workspace-diagnostics"
    description: ClassVar[str] = "Diagnostics across the project"

    def available(self, ctx: FindContext) -> bool:
        return True

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Here]]:
        within = Location(ctx.host.id, ctx.root)
        shown = ctx.api.service(ShownDiagnostics)
        opened: set[Location] = set()
        for b in ctx.api.buffers.all():
            loc = b.location
            if loc is not None and loc.host == within.host and loc.path.is_relative_to(within.path):
                opened.add(loc)
                for entry in shown_entries(shown.current(b), b, f"{shown_path(loc, ctx.root)}:"):
                    yield entry
        async with ctx.api.ask(WorkspaceDiagnostics(within=within), at=within) as asking:
            answers = await asking.collect()
        for answer in answers:
            for f in answer.value:
                if f.location in opened:
                    continue
                for d in f.items:
                    yield diagnostic_entry(d, answer.provider, f.location, f"{shown_path(f.location, ctx.root)}:")


PICKERS: tuple[type[Picker[Any]], ...] = (
    DefinitionsPicker, DeclarationsPicker, TypeDefinitionsPicker, ImplementationsPicker, ReferencesPicker,
    SymbolsPicker, WorkspaceSymbolsPicker, DiagnosticsPicker, WorkspaceDiagnosticsPicker,
)
