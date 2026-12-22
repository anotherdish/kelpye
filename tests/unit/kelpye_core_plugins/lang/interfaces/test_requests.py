"""The ``lang`` Plugin's value types: language Requests and their answers
(lang/interfaces/requests.py) and Workspace Edits (lang/interfaces/edits.py).
"""

from __future__ import annotations

import inspect
from pathlib import PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.provider import REQUEST_NAME, Request
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.lang.interfaces import requests
from kelpye_core_plugins.lang.interfaces.edits import (
    EditOutcome,
    EditReport,
    RenameFile,
    TextFileEdit,
    WorkspaceEdit,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeAction,
    CodeActionKind,
    CompletionItem,
    FormatOptions,
    Rename,
    Trigger,
    TriggerKind,
)
from tests.unit.interfaces.harness import async_test, core

HERE = Position(0, 0)
EDIT = TextEdit(Range(HERE, HERE), "x")
A = Location(LOCAL, PurePosixPath("/a"))


def request_types() -> list[type[Request[Any]]]:
    return [c for _, c in inspect.getmembers(requests, inspect.isclass)
            if issubclass(c, Request) and "name" in vars(c)]


def test_request_names_unique_and_valid() -> None:
    names = [c.name for c in request_types()]
    assert len(names) == len(set(names)) == 19
    assert all(REQUEST_NAME.fullmatch(n) for n in names)


def test_edits_flags() -> None:
    assert {c.name for c in request_types() if c.edits} == {
        "completion", "resolve-completion", "code-actions", "run-code-action", "format", "rename",
        "file-move-edits"}


def test_only_running_a_code_action_acts() -> None:
    assert {c.name for c in request_types() if c.acts} == {"run-code-action"}


def test_code_action_kind_within() -> None:
    ruff = CodeActionKind("source.fixAll.ruff")
    assert ruff.within(CodeActionKind.SOURCE_FIX_ALL)
    assert ruff.within(CodeActionKind.SOURCE)
    assert ruff.within(ruff)
    assert not CodeActionKind.SOURCE.within(CodeActionKind.SOURCE_FIX_ALL)
    assert not CodeActionKind("sourcery").within(CodeActionKind.SOURCE)  # whole segments only
    assert CodeActionKind.REFACTOR_EXTRACT.within(CodeActionKind.REFACTOR)
    assert not CodeActionKind.QUICKFIX.within(CodeActionKind.REFACTOR)


def test_code_action_kind_rejects_bad() -> None:
    for bad in ("", ".a", "a.", "a..b", "a b", "a/b"):
        with pytest.raises(ValueError):
            CodeActionKind(bad)


def test_workspace_edit_nonempty() -> None:
    with pytest.raises(ValueError):
        WorkspaceEdit(())
    assert WorkspaceEdit((TextFileEdit(location=A, version=None, edits=(EDIT,)),)).operations


def test_rename_file_to_itself_rejected() -> None:
    with pytest.raises(ValueError):
        RenameFile(source=A, target=A)


def test_edit_report_consistent() -> None:
    op = TextFileEdit(location=A, version=None, edits=(EDIT,))
    EditReport(outcome=EditOutcome.APPLIED, done=(op,), saved=(A,))
    EditReport(outcome=EditOutcome.REFUSED, failed=op, reason="outside the root")
    EditReport(outcome=EditOutcome.ABORTED, failed=op, reason="exists")
    bads: tuple[dict[str, Any], ...] = (
        {"outcome": EditOutcome.APPLIED, "reason": "why"},
        {"outcome": EditOutcome.REFUSED},  # no reason
        {"outcome": EditOutcome.REFUSED, "done": (op,), "reason": "r"},  # refused changes nothing
        {"outcome": EditOutcome.ABORTED, "reason": "r"},  # no failed operation
    )
    for bad in bads:
        with pytest.raises(ValueError):
            EditReport(**bad)


def test_completion_item_label_nonempty() -> None:
    with pytest.raises(ValueError):
        CompletionItem(label="", edit=EDIT)
    with pytest.raises(ValueError):
        CodeAction(title="")


def test_data_not_compared() -> None:
    assert CompletionItem(label="x", edit=EDIT, data=1) == CompletionItem(label="x", edit=EDIT, data=2)
    assert CodeAction(title="t", data={"a": 1}) == CodeAction(title="t", data=None)
    assert CodeAction(title="t") != CodeAction(title="u")


def test_format_options_validated() -> None:
    for bad in (0, -1, True):
        with pytest.raises(ValueError):
            FormatOptions(tab_size=bad, insert_spaces=True)
    assert FormatOptions(tab_size=4, insert_spaces=False).tab_size == 4


def test_trigger_character_only_when_typed() -> None:
    for bad in ((TriggerKind.TYPED, None), (TriggerKind.INVOKED, "."), (TriggerKind.TYPED, "::")):
        with pytest.raises(ValueError):
            Trigger(*bad)
    assert Trigger(TriggerKind.TYPED, ".").character == "."


@async_test
async def test_rename_new_name_nonempty() -> None:
    async with core(attach=False) as (api, _):
        b = api.buffers.create("b")
        with pytest.raises(ValueError):
            Rename(buffer=b, position=HERE, new_name="")
        assert Rename(buffer=b, position=HERE, new_name="y").version == b.version
