"""``CodeActions`` from ``textDocument/codeAction``, and ``RunCodeAction``
for the actions it offered.

Running one: resolve it (``codeAction/resolve``) when it has neither edit
nor command and the server can; apply its edit through ``WorkspaceEdits``
confined to the client's root; only if that applied, send its command,
to this server only, with the server's ``workspace/applyEdit``s during it
confirmed in the action's View. An action's ``data`` is ``_Action``,
naming the run that offered it: another run refuses it (ProviderGone).
Only diagnostics this run reported (``diagnostics.Reported``) go back to
it as context.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from lsprotocol import types as lsp

from kelpye.interfaces.runtime.provider import Handler, ProviderGone
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport, WorkspaceEdits
from kelpye_core_plugins.lang.interfaces.requests import CodeAction, CodeActions, RunCodeAction
from kelpye_core_plugins.lsp.implementations.features.base import (
    CODE_ACTION,
    CODE_ACTION_RESOLVE,
    EXECUTE_COMMAND,
    Family,
    Run,
)
from kelpye_core_plugins.lsp.implementations.features.diagnostics import Reported
from kelpye_core_plugins.lsp.interfaces import convert


@dataclass(frozen=True, slots=True, eq=False)
class _Action:
    run: str  # Run.id
    item: lsp.Command | lsp.CodeAction


def merged(reports: Sequence[EditReport]) -> EditReport:
    """One report for an action's edit and its command's: APPLIED with
    everything done if all were, else the first that wasn't."""
    for i, r in enumerate(reports):
        if r.outcome is not EditOutcome.APPLIED:
            if r.outcome is EditOutcome.ABORTED:
                before = reports[:i]
                return replace(r, done=tuple(op for p in before for op in p.done) + r.done,
                               saved=tuple(loc for p in before for loc in p.saved) + r.saved)
            return r
    return EditReport(outcome=EditOutcome.APPLIED, done=tuple(op for r in reports for op in r.done),
                      saved=tuple(loc for r in reports for loc in r.saved))


def build(run: Run) -> list[Handler[Any] | None]:
    client = run.client
    options = client.options(lsp.TEXT_DOCUMENT_CODE_ACTION)
    resolves = isinstance(options, lsp.CodeActionOptions) and bool(options.resolve_provider)

    async def offer(request: CodeActions) -> tuple[CodeAction, ...] | None:
        snap = run.snapshot(request)
        if snap is None:
            return None
        span = snap.positions(client.encoding, request.range.start, request.range.end)
        if span is None:
            return None
        context = lsp.CodeActionContext(
            diagnostics=[d.data.diagnostic for d in request.diagnostics
                         if isinstance(d.data, Reported) and d.data.run == run.id],
            only=sorted(k.value for k in request.only) if request.only is not None else None,
            trigger_kind=lsp.CodeActionTriggerKind.Invoked)
        result = await client.request(CODE_ACTION, lsp.CodeActionParams(snap.document, lsp.Range(*span), context),
                                      flush=request.buffer)
        with run.converting(FAMILY.name, len(result or ())) as kept:
            out = convert.actions(result, snap.text, run.host, client.encoding)
            kept(len(out))
        actions = tuple(replace(a, data=_Action(run.id, a.data)) for a in out
                        if isinstance(a.data, lsp.Command | lsp.CodeAction))
        return actions or None

    async def apply(edit: lsp.WorkspaceEdit, action: RunCodeAction) -> EditReport:
        converted = convert.workspace_edit(edit, run.host, client.encoding)
        if converted is None:
            return EditReport(outcome=EditOutcome.REFUSED, reason=f"{run.server}'s edit can't be applied")
        edits = run.api.service(WorkspaceEdits)
        return await asyncio.shield(edits.apply(converted, root=client.key.root,
                                                title=f"{action.action.title} [{run.server}]",
                                                confirm_in=action.view))

    async def execute(command: lsp.Command, action: RunCodeAction) -> list[EditReport]:
        with client.expecting_edits(action.view) as reports:
            await client.request(EXECUTE_COMMAND, lsp.ExecuteCommandParams(command.command, command.arguments),
                                 flush=None)
        return reports

    async def act(request: RunCodeAction) -> EditReport | None:
        held = request.action.data
        if not isinstance(held, _Action) or held.run != run.id:
            raise ProviderGone(run.server)
        item = held.item
        if isinstance(item, lsp.Command):
            return merged(await execute(item, request))
        if item.disabled is not None:
            return EditReport(outcome=EditOutcome.REFUSED, reason=item.disabled.reason or "disabled")
        if item.edit is None and item.command is None and resolves:
            item = await client.request(CODE_ACTION_RESOLVE, item, flush=None)
        reports: list[EditReport] = []
        if item.edit is not None:
            reports.append(await apply(item.edit, request))
            if reports[-1].outcome is not EditOutcome.APPLIED:
                return reports[-1]
        if item.command is not None:
            reports += await execute(item.command, request)
        return merged(reports)

    return [run.answering(CodeActions, (lsp.TEXT_DOCUMENT_CODE_ACTION,), offer),
            run.answering(RunCodeAction, (lsp.TEXT_DOCUMENT_CODE_ACTION,), act)]


FAMILY = Family("actions", build)
