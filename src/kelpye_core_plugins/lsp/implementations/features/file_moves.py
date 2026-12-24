"""``FileMoveEdits`` from ``workspace/willRenameFiles``, and
``workspace/didRenameFiles`` once a file has moved (``FileMoved``), for a
server whose ``workspace.fileOperations`` filters cover the file.

Only static capabilities are read: dynamic registration isn't offered. A
result that can't be used raises, so the asker can tell it from a server
with nothing to change. An open Buffer the server names no version for
gets the version it last had, so edits made since are noticed.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.hosts.host import FileKind, HostError
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.events import EventRecord, FileMoved
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Handler
from kelpye_core_plugins.lang.interfaces.edits import TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import FileMoveEdits
from kelpye_core_plugins.lsp.implementations.features.base import WILL_RENAME_FILES, Family, Run, family_feature
from kelpye_core_plugins.lsp.implementations.registrations import glob
from kelpye_core_plugins.lsp.implementations.sync import uri_of
from kelpye_core_plugins.lsp.interfaces.client import Feature, LanguageClient
from kelpye_core_plugins.lsp.interfaces.convert import workspace_edit

_KINDS = {lsp.FileOperationPatternKind.File: FileKind.FILE, lsp.FileOperationPatternKind.Folder: FileKind.DIRECTORY}


def _operations(client: LanguageClient) -> lsp.FileOperationOptions:
    workspace = client.capabilities.workspace if client.capabilities is not None else None
    return (workspace.file_operations if workspace is not None else None) or lsp.FileOperationOptions()


def covers(options: lsp.FileOperationRegistrationOptions, path: str, kind: FileKind) -> bool:
    """Whether one of the filters wants the file or directory at ``path``."""

    def one(f: lsp.FileOperationFilter) -> bool:
        p = f.pattern
        if f.scheme not in (None, "file") or (p.matches is not None and _KINDS[p.matches] is not kind):
            return False
        if p.options is not None and p.options.ignore_case:
            return glob(p.glob.lower(), path.lower())
        return glob(p.glob, path)

    return any(one(f) for f in options.filters)


async def _kind(api: PluginApi, location: Location) -> FileKind | None:
    try:
        return (await (await api.host(location.host)).stat(location.path)).kind
    except (HostError, OSError):
        return None  # a Buffer's that was never saved


def _params(source: Location, target: Location) -> lsp.RenameFilesParams:
    return lsp.RenameFilesParams([lsp.FileRename(uri_of(source), uri_of(target))])


def _versioned(run: Run, edit: WorkspaceEdit) -> WorkspaceEdit | None:
    """``edit`` without its empty parts, each open Buffer's with a version."""
    out = []
    for op in edit.operations:
        if isinstance(op, TextFileEdit):
            if not op.edits:
                continue
            if op.version is None and (buffer := run.api.buffers.find(op.location)) is not None:
                sent = run.client.sent(buffer)
                op = dataclasses.replace(op, version=sent.version if sent is not None else buffer.version)
        out.append(op)
    return WorkspaceEdit(tuple(out)) if out else None


def build(run: Run) -> list[Handler[Any] | None]:
    options = _operations(run.client).will_rename
    if options is None:
        return []

    async def edits(request: FileMoveEdits) -> WorkspaceEdit | None:
        if request.source.host != run.host:
            return None
        kind = await _kind(run.api, request.source)
        if kind is None or not covers(options, str(request.source.path), kind):
            return None
        result = await run.client.request(WILL_RENAME_FILES, _params(request.source, request.target), flush=None)
        if result is None or not (result.document_changes or result.changes):
            return None
        with run.converting(FAMILY.name, 1) as kept:
            edit = workspace_edit(result, run.host, run.client.encoding)
            if edit is None:
                raise ValueError(f"{run.server}'s edit can't be used")
            kept(1)
        return _versioned(run, edit)

    return [FileMoveEdits.answered_by(edits)]


FAMILY = Family("file-moves", build)


def feature(api: PluginApi) -> Feature:
    family = family_feature(api, FAMILY)

    def start(client: LanguageClient, registrar: Registrar) -> None:
        family(client, registrar)
        options = _operations(client).did_rename
        if options is None:
            return

        async def moved(record: EventRecord[FileMoved]) -> None:
            source, target = record.event.source, record.event.target
            if source.host != client.key.host or not source.is_within(client.key.root):
                return
            kind = await _kind(api, target)
            if kind is not None and covers(options, str(source.path), kind):
                client.notify(lsp.WORKSPACE_DID_RENAME_FILES, _params(source, target))

        registrar.in_scope(GLOBAL).subscribe(FileMoved, moved)

    return start
