"""``Diagnostics`` and ``WorkspaceDiagnostics`` from the server's
``textDocument/publishDiagnostics``.

Each publish is converted once, against the text the run sent as the
version it names (the last sent when it names none; dropped when that
version is no longer kept). A file not open is kept only under the root,
with units taken as code points, and at most ``DIAGNOSTIC_FILES`` files
are kept. An empty publish forgets the file. The Provider is registered on
the first publish, and ``DiagnosticsChanged`` is emitted once per loop
iteration for the files published in it. A Diagnostic's ``data`` is
``Reported``: the run's own, given back to it with ``CodeActions``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace

from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.extension import ChildRegistrar, Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.lang.interfaces.requests import (
    Diagnostic,
    DiagnosticReport,
    Diagnostics,
    DiagnosticsChanged,
    FileDiagnostics,
    WorkspaceDiagnostics,
)
from kelpye_core_plugins.lsp.implementations.clients import root_path
from kelpye_core_plugins.lsp.implementations.features.base import Run
from kelpye_core_plugins.lsp.interfaces import convert
from kelpye_core_plugins.lsp.interfaces.client import Feature, LanguageClient
from kelpye_core_plugins.lsp.interfaces.sync import location_of

WORKSPACE_FILES = 2000
"""The most files a ``WorkspaceDiagnostics`` answer lists."""


@dataclass(frozen=True, slots=True, eq=False)
class Reported:
    """A Diagnostic as the run ``run`` (``Run.id``) published it."""

    run: str
    diagnostic: lsp.Diagnostic


@dataclass(frozen=True, slots=True)
class _File:
    version: int | None  # None: not open when published
    items: tuple[Diagnostic, ...]


def feature(api: PluginApi) -> Feature:
    def start(client: LanguageClient, registrar: Registrar) -> None:
        run = Run(api, client, registrar)
        files: dict[Location, _File] = {}
        pending: set[Location] = set()
        child: ChildRegistrar | None = None

        def flush() -> None:
            changed = frozenset(pending)
            pending.clear()
            if changed:
                registrar.emit(DiagnosticsChanged(scope=root_path(client.key.root), locations=changed))

        def published(params: lsp.PublishDiagnosticsParams) -> None:
            nonlocal child
            location = location_of(params.uri, run.host)
            if location is None:
                return
            if not params.diagnostics:
                if files.pop(location, None) is not None:
                    changed(location)
                return
            buffer = api.buffers.find(location)
            sent = client.sent(buffer) if buffer is not None else None
            if sent is not None:
                version = params.version if params.version is not None else sent.version
                text = sent.text_at(version)
                if text is None:
                    return  # older than what is kept
            elif location.is_within(client.key.root) and (location in files or len(files) < convert.DIAGNOSTIC_FILES):
                version, text = None, None
            else:
                return
            with run.converting("diagnostics", min(len(params.diagnostics), convert.DIAGNOSTICS_PER_FILE)) as kept:
                items = convert.diagnostics(params.diagnostics, text, run.host, client.encoding, run.texts())
                kept(len(items))
            files[location] = _File(version, tuple(
                replace(d, data=Reported(run.id, d.data)) for d in items if isinstance(d.data, lsp.Diagnostic)))
            if child is None:
                child = registrar.child("diagnostics")
                child.add_provider(run.server, Diagnostics.answered_by(diagnostics),
                                   WorkspaceDiagnostics.answered_by(workspace))
            changed(location)

        def changed(location: Location) -> None:
            if not pending:
                asyncio.get_running_loop().call_soon(flush)
            pending.add(location)

        async def diagnostics(request: Diagnostics) -> DiagnosticReport | None:
            buffer = request.buffer
            if buffer.location is None or client.sent(buffer) is None:
                return None
            found = files.get(buffer.location)
            if found is None:
                return None
            return DiagnosticReport(found.version if found.version is not None else request.version, found.items)

        async def workspace(request: WorkspaceDiagnostics) -> tuple[FileDiagnostics, ...] | None:
            out = [FileDiagnostics(loc, f.items) for loc, f in files.items() if loc.is_within(request.within)]
            return tuple(out[:WORKSPACE_FILES]) or None

        client.on_notification(lsp.TEXT_DOCUMENT_PUBLISH_DIAGNOSTICS, lsp.PublishDiagnosticsParams, published)

    return start

