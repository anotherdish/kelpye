"""What every lsp feature shares: the typed LSP methods, a run's view of
its client (``Run``), and ``Family``, a set of Request handlers registered
as one Provider named after the server.

A family's Provider lives on a child of the run's Registrar at
``directory(root)``, so it goes with the run. Its handlers are rebuilt
whenever the server's registrations change, and the Provider is replaced
only if the Request types it answers changed. Every handler of a
``BufferRequest`` answers None, sending nothing, for a Buffer the run
hasn't opened or whose method the server doesn't offer for it.

Snapshot discipline: a handler takes the Buffer's (version, text)
synchronously right before the request that flushes it, so the text it
converts the answer against is the text the server saw.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.extension import ChildRegistrar, Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import BufferRequest, Handler, Request
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.text import Position, PositionEncoding, Text
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeActions,
    Completions,
    PrepareRename,
    Rename,
    ResolveCompletion,
    RunCodeAction,
)
from kelpye_core_plugins.lsp.implementations.sync import uri_of
from kelpye_core_plugins.lsp.interfaces import SERVERS
from kelpye_core_plugins.lsp.interfaces.client import Feature, LanguageClient, Method
from kelpye_core_plugins.lsp.interfaces.convert import Texts, to_lsp

# --- methods -------------------------------------------------------------------------------------------

type Located = lsp.Location | Sequence[lsp.Location] | Sequence[lsp.LocationLink] | None

HOVER: Method[lsp.HoverParams, lsp.Hover | None] = Method(lsp.TEXT_DOCUMENT_HOVER, lsp.HoverResponse)
DEFINITION: Method[lsp.DefinitionParams, Located] = Method(lsp.TEXT_DOCUMENT_DEFINITION, lsp.DefinitionResponse)
DECLARATION: Method[lsp.DeclarationParams, Located] = Method(lsp.TEXT_DOCUMENT_DECLARATION,
                                                            lsp.DeclarationResponse)
TYPE_DEFINITION: Method[lsp.TypeDefinitionParams, Located] = Method(lsp.TEXT_DOCUMENT_TYPE_DEFINITION,
                                                                    lsp.TypeDefinitionResponse)
IMPLEMENTATION: Method[lsp.ImplementationParams, Located] = Method(lsp.TEXT_DOCUMENT_IMPLEMENTATION,
                                                                   lsp.ImplementationResponse)
REFERENCES: Method[lsp.ReferenceParams, Sequence[lsp.Location] | None] = Method(lsp.TEXT_DOCUMENT_REFERENCES,
                                                                                lsp.ReferencesResponse)
DOCUMENT_SYMBOL: Method[lsp.DocumentSymbolParams,
                        Sequence[lsp.SymbolInformation] | Sequence[lsp.DocumentSymbol] | None] = Method(
    lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL, lsp.DocumentSymbolResponse)
WORKSPACE_SYMBOL: Method[lsp.WorkspaceSymbolParams,
                         Sequence[lsp.SymbolInformation] | Sequence[lsp.WorkspaceSymbol] | None] = Method(
    lsp.WORKSPACE_SYMBOL, lsp.WorkspaceSymbolResponse)
PREPARE_RENAME: Method[lsp.PrepareRenameParams,
                       lsp.Range | lsp.PrepareRenamePlaceholder | lsp.PrepareRenameDefaultBehavior | None] = Method(
    lsp.TEXT_DOCUMENT_PREPARE_RENAME, lsp.PrepareRenameResponse)
RENAME: Method[lsp.RenameParams, lsp.WorkspaceEdit | None] = Method(lsp.TEXT_DOCUMENT_RENAME, lsp.RenameResponse)
CODE_ACTION: Method[lsp.CodeActionParams, Sequence[lsp.Command | lsp.CodeAction] | None] = Method(
    lsp.TEXT_DOCUMENT_CODE_ACTION, lsp.CodeActionResponse)
CODE_ACTION_RESOLVE: Method[lsp.CodeAction, lsp.CodeAction] = Method(lsp.CODE_ACTION_RESOLVE,
                                                                     lsp.CodeActionResolveResponse)
EXECUTE_COMMAND: Method[lsp.ExecuteCommandParams, Any] = Method(lsp.WORKSPACE_EXECUTE_COMMAND,
                                                                lsp.ExecuteCommandResponse)
FORMATTING: Method[lsp.DocumentFormattingParams, Sequence[lsp.TextEdit] | None] = Method(
    lsp.TEXT_DOCUMENT_FORMATTING, lsp.DocumentFormattingResponse)
RANGE_FORMATTING: Method[lsp.DocumentRangeFormattingParams, Sequence[lsp.TextEdit] | None] = Method(
    lsp.TEXT_DOCUMENT_RANGE_FORMATTING, lsp.DocumentRangeFormattingResponse)
WILL_RENAME_FILES: Method[lsp.RenameFilesParams, lsp.WorkspaceEdit | None] = Method(
    lsp.WORKSPACE_WILL_RENAME_FILES, lsp.WillRenameFilesResponse)
COMPLETION: Method[lsp.CompletionParams, Sequence[lsp.CompletionItem] | lsp.CompletionList | None] = Method(
    lsp.TEXT_DOCUMENT_COMPLETION, lsp.CompletionResponse)
COMPLETION_RESOLVE: Method[lsp.CompletionItem, lsp.CompletionItem] = Method(lsp.COMPLETION_ITEM_RESOLVE,
                                                                            lsp.CompletionResolveResponse)

# --- a run ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Snapshot:
    """A Buffer as its request is sent: the server answers about ``text``."""

    location: Location
    version: int
    text: Text

    @property
    def document(self) -> lsp.TextDocumentIdentifier:
        return lsp.TextDocumentIdentifier(uri_of(self.location))

    def positions(self, encoding: PositionEncoding, *points: Position) -> list[lsp.Position] | None:
        """``points`` in the server's units; None if one isn't in the text."""
        try:
            return to_lsp(self.text, encoding, points)
        except ValueError:
            return None


class Run:
    """One run of a client, as its features see it. Its ``id`` marks what
    its answers hand out (diagnostics, code actions, completion items), so
    a later run, or another server, refuses them."""

    def __init__(self, api: PluginApi, client: LanguageClient, registrar: Registrar) -> None:
        self.api = api
        self.client = client
        self.registrar = registrar
        self.id = registrar.owner
        """This run's own owner's name: what marks its answers."""
        self.server = client.key.server
        self.host = client.key.host
        spec = api.settings.get(SERVERS).get(self.server)
        self.exclude: frozenset[type[Request[Any]]] = spec.exclude if spec is not None else frozenset()

    def supports(self, method: str, request: Request[Any] | None = None) -> bool:
        """The server offers ``method``, for ``request``'s Buffer if it has one."""
        buffer = request.buffer if isinstance(request, BufferRequest) else None
        return self.client.options(method, buffer) is not None

    def snapshot(self, request: BufferRequest[Any]) -> Snapshot | None:
        """``request``'s Buffer now, if it is still at the request's version
        and open with this run. Take it right before the request that
        flushes the Buffer, with no ``await`` between."""
        buffer = request.buffer
        if buffer.location is None or buffer.version != request.version or self.client.sent(buffer) is None:
            return None
        return Snapshot(buffer.location, buffer.version, buffer.text)

    def texts(self, snapshot: Snapshot | None = None) -> Texts:
        """What a result's ranges in a file are against: ``snapshot`` for its
        file, else what this run last sent of an open Buffer, else the open
        Buffer's text; None (code points) for a file not open."""

        def text(location: Location) -> Text | None:
            if snapshot is not None and location == snapshot.location:
                return snapshot.text
            buffer = self.api.buffers.find(location)
            if buffer is None:
                return None
            sent = self.client.sent(buffer)
            return sent.text if sent is not None else buffer.text

        return text

    @contextmanager
    def converting(self, family: str, given: int) -> Generator[Callable[[int], None]]:
        """Time a conversion of ``given`` items as an ``lsp.convert`` span;
        call what it gives with the number kept."""
        with self.registrar.span("lsp.convert", family=Label(family), items=given) as span:
            def kept(n: int) -> None:
                span.set("kept", n)
                span.set("dropped", max(given - n, 0))

            yield kept

    def answering[Q: Request[Any], R](self, kind: type[Q], methods: Sequence[str],
                                      fn: Callable[[Q], Awaitable[R | None]]) -> Handler[Any] | None:
        """A Handler for ``kind`` if the server offers one of ``methods``;
        for a ``BufferRequest`` it answers None, sending nothing, unless the
        Buffer is open with this run and one of them covers it."""
        if not any(self.supports(m) for m in methods):
            return None

        async def answer(request: Q) -> R | None:
            if isinstance(request, BufferRequest) and (
                    self.client.sent(request.buffer) is None or not any(self.supports(m, request) for m in methods)):
                return None
            return await fn(request)

        return kind.answered_by(answer)


# --- families ------------------------------------------------------------------------------------------

PAIRS: tuple[tuple[type[Request[Any]], type[Request[Any]]], ...] = (
    (Completions, ResolveCompletion), (CodeActions, RunCodeAction), (PrepareRename, Rename))
"""Request types answered together: excluding one excludes both."""


@dataclass(frozen=True, slots=True)
class Family:
    """``build`` gives the handlers the server supports now (None for one
    it doesn't); called again after each registration change, so it must
    be cheap and keep no state of its own."""

    name: str
    build: Callable[[Run], Sequence[Handler[Any] | None]]


def excluded(exclude: frozenset[type[Request[Any]]]) -> frozenset[type[Request[Any]]]:
    """``exclude`` with the other half of each pair it names."""
    out = set(exclude)
    for a, b in PAIRS:
        if a in out or b in out:
            out |= {a, b}
    return frozenset(out)


def family_feature(api: PluginApi, family: Family) -> Feature:
    """Register ``family``'s handlers for each run as one Provider named
    after the server, re-registering when what it answers changes."""

    def feature(client: LanguageClient, registrar: Registrar) -> None:
        run = Run(api, client, registrar)
        skip = excluded(run.exclude)
        answers: frozenset[type[Request[Any]]] = frozenset()
        child: ChildRegistrar | None = None

        def refresh() -> None:
            nonlocal answers, child
            handlers = [h for h in family.build(run) if h is not None and h.request not in skip]
            now = frozenset(h.request for h in handlers)
            if now == answers and (child is not None or not now):
                return
            if child is not None:
                child.close()
                child = None
            answers = now
            if handlers:
                child = registrar.child(family.name)
                child.add_provider(run.server, *handlers)

        refresh()
        client.on_registrations(refresh)

    return feature
