"""The server's ``workspace/applyEdit``, always confined to the client's
root.

While a command expects the server's edits (``LanguageClient.expecting_edits``)
they are applied as part of it, confirmed in its View. An unsolicited one
is first confirmed by the user, asked by the labelled ``lsp:<server>``
owner and listing the files it touches; then it is applied with nothing to
confirm in, so its deletes and overwrites are refused. Without a Client to
ask in, or unattended, it isn't applied; the client refuses one while
another unsolicited edit waits.
"""

from __future__ import annotations

import asyncio

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.command import Unattended
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.prompt import USER, PromptCancelled
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport, RenameFile, WorkspaceEdit, WorkspaceEdits
from kelpye_core_plugins.lsp.implementations.log import clean
from kelpye_core_plugins.lsp.interfaces import LABEL_PREFIX
from kelpye_core_plugins.lsp.interfaces.client import Expected, Feature, LanguageClient
from kelpye_core_plugins.lsp.interfaces.convert import LABEL, workspace_edit

LISTED = 20
"""The most files a confirmation names; the rest are counted."""


def _files(edit: WorkspaceEdit) -> str:
    paths = list(dict.fromkeys(str(loc.path) for op in edit.operations
                               for loc in ((op.source, op.target) if isinstance(op, RenameFile) else (op.location,))))
    more = len(paths) - LISTED
    return ", ".join(paths[:LISTED]) + (f" and {more} more" if more > 0 else "")


def _refused(reason: str) -> EditReport:
    return EditReport(outcome=EditOutcome.REFUSED, reason=reason)


def feature(api: PluginApi) -> Feature:
    def start(client: LanguageClient, registrar: Registrar) -> None:
        server = client.key.server
        asker = registrar.child("apply-edit", label=f"{LABEL_PREFIX}{server}")

        async def confirmed(title: str, files: str) -> str | None:
            """Why the user didn't confirm; None if they did."""
            ctx = api.active_client()
            if ctx is None:
                return "no Client to confirm it in"
            with asker.acting():
                try:
                    yes = await ctx.prompt.confirm(clean(f"{title}: {server} asks to change {files}. Apply?"),
                                                   answerer=USER)
                except PromptCancelled:
                    return "cancelled"
                except (Unattended, RuntimeError):
                    return "no one to confirm it"
            return None if yes else "declined"

        async def apply(params: lsp.ApplyWorkspaceEditParams, expected: Expected | None) -> EditReport:
            edit = workspace_edit(params.edit, client.key.host, client.encoding)
            if edit is None:
                return _refused(f"{server}'s edit can't be applied")
            title = clean((params.label or f"{server} edit")[:LABEL])
            confirm_in = expected.view if expected is not None else None
            if expected is None and (why := await confirmed(title, _files(edit))) is not None:
                return _refused(f"not confirmed: {why}")
            return await asyncio.shield(api.service(WorkspaceEdits).apply(
                edit, root=client.key.root, title=f"{title} [{server}]", confirm_in=confirm_in))

        client.on_apply_edit(apply)

    return start
