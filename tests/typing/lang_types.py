"""Static contract for lang/interfaces, checked by ``pyrefly check tests/typing``.

Rejected (checked by hand, can't live in a passing file): a ``Rename``
handler returning ``tuple[TextEdit, ...]``; ``Hover.answered_by`` with a
function taking ``Definition``.
"""

from __future__ import annotations

from typing import assert_type

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.runtime.provider import Answer, Handler, ProviderRef
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, TextEdit
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.edits import EditReport, WorkspaceEdit, WorkspaceEdits, provider_root
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeActions,
    CodeLocation,
    CompletionItem,
    CompletionList,
    Completions,
    Definition,
    Format,
    Hover,
    HoverDoc,
    Rename,
    ResolveCompletion,
    RunCodeAction,
    Trigger,
    TriggerKind,
)


async def rename(request: Rename) -> WorkspaceEdit | None:
    assert_type(request.new_name, str)
    return None


async def hover(request: Hover) -> HoverDoc | None:
    assert_type(request.position, Position)
    return None


async def definition(request: Definition) -> tuple[CodeLocation, ...] | None:
    return ()


async def format(request: Format) -> tuple[TextEdit, ...] | None:
    return None


async def complete(request: Completions) -> CompletionList | None:
    return None


async def resolve(request: ResolveCompletion) -> CompletionItem | None:
    return request.item


async def actions(request: CodeActions) -> tuple[CodeAction, ...] | None:
    return None


async def run(request: RunCodeAction) -> EditReport | None:
    return None


async def check(api: Registrar, buffer: Buffer, provider: ProviderRef, view: View) -> None:
    assert_type(Rename.answered_by(rename), Handler[WorkspaceEdit])
    assert_type(Hover.answered_by(hover), Handler[HoverDoc])
    assert_type(Definition.answered_by(definition), Handler[tuple[CodeLocation, ...]])
    assert_type(Format.answered_by(format), Handler[tuple[TextEdit, ...]])
    assert_type(Completions.answered_by(complete), Handler[CompletionList])
    assert_type(ResolveCompletion.answered_by(resolve), Handler[CompletionItem])
    assert_type(CodeActions.answered_by(actions), Handler[tuple[CodeAction, ...]])
    assert_type(RunCodeAction.answered_by(run), Handler[EditReport])

    renaming = Rename(buffer=buffer, position=Position(0, 0), new_name="x")
    assert_type(await api.ask(renaming).first(), Answer[WorkspaceEdit] | None)
    request = Completions(buffer=buffer, position=Position(0, 0), trigger=Trigger(TriggerKind.INVOKED))
    assert_type(await api.ask_one(provider, request), CompletionList | None)

    edit = await api.ask_one(provider, renaming)
    if edit is not None:
        root = provider_root(provider, buffer)
        assert_type(root, Location)
        report = await api.service(WorkspaceEdits).apply(edit, root=root, title="rename", confirm_in=view)
        assert_type(report, EditReport)
