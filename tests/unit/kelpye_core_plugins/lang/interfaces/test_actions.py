"""``lang-action-pick``: every Provider's code actions, labelled, preferred
first; disabled ones can't be chosen; the chosen one is run by the Provider
that offered it."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import PROVIDERS_ORDER, PROVIDERS_TIMEOUT
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.lang.interfaces.commands import lang_action_pick
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport
from kelpye_core_plugins.lang.interfaces.requests import CodeAction, CodeActionKind, CodeActions, RunCodeAction
from tests.unit.fakes.providers import Slow
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    diag,
    linter,
    provider,
    refreshed,
    setup,
    shown_file,
)

TEXT = "import os\nx = 1\n"
APPLIED = EditReport(outcome=EditOutcome.APPLIED)
FIX = CodeAction(title="Remove unused import", kind=CodeActionKind.QUICKFIX, preferred=True)
SORT = CodeAction(title="Sort imports", kind=CodeActionKind.SOURCE_ORGANIZE_IMPORTS)
EXTRACT = CodeAction(title="Extract variable", kind=CodeActionKind.REFACTOR_EXTRACT)
BROKEN = CodeAction(title="Inline", kind=CodeActionKind.REFACTOR, disabled="nothing to inline")


async def choosing(api: UserApi, **args: Any) -> asyncio.Task[Any]:
    task = asyncio.create_task(api.commands.run(lang_action_pick.with_args(**args)))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if task.done():
        task.result()
    return task


def offered(api: UserApi) -> list[tuple[str, str]]:
    active = client(api).prompt.active
    assert active is not None
    return [(c.label, c.detail) for c in active.candidates]


@async_test
async def test_all_labelled_preferred_first(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "ruff", {CodeActions: (SORT, FIX)})
        provider(api, "py", {CodeActions: (EXTRACT,)})
        api.values.set(PROVIDERS_ORDER, ("ruff", "py"))
        task = await choosing(api)
        assert offered(api) == [("Remove unused import", "quickfix preferred [ruff]"),
                                ("Sort imports", "source.organizeImports [ruff]"),
                                ("Extract variable", "refactor.extract [py]")]
        client(api).prompt.cancel()
        await task


@async_test
async def test_disabled_not_choosable(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {CodeActions: (BROKEN, EXTRACT), RunCodeAction: APPLIED})
        task = await choosing(api)
        assert [label for label, _ in offered(api)] == ["Extract variable"]
        client(api).prompt.cancel()
        await task
        with pytest.raises(ValueError, match="nothing to inline"):
            await api.commands.run(lang_action_pick.with_args(title="Inline"))


@async_test
async def test_run_asked_of_offerer(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        lint = linter(api, diag(0, 7, "unused os"))
        lint.changed()
        await refreshed(api, b)
        ruff = provider(api, "ruff", {CodeActions: (FIX,), RunCodeAction: APPLIED})
        py = provider(api, "py", {CodeActions: (EXTRACT,), RunCodeAction: APPLIED})
        api.values.set(PROVIDERS_ORDER, ("ruff", "py"))
        task = await choosing(api)
        client(api).prompt.select(1)  # py's Extract variable
        client(api).prompt.accept()
        assert await asyncio.wait_for(task, 5) == "applied"
        [run] = py.asked_of(RunCodeAction)
        assert run.action == EXTRACT and run.view is v
        assert ruff.asked_of(RunCodeAction) == []
        [asked] = ruff.asked_of(CodeActions)
        assert [d.message for d in asked.diagnostics] == []  # the cursor at 0:0 isn't on "os"
        v.select(v.selections.cursor(Position(0, 8)))
        await api.commands.run(lang_action_pick.with_args(title=FIX.title))
        assert [d.message for d in ruff.asked_of(CodeActions)[1].diagnostics] == ["unused os"]


@async_test
async def test_title_arg_no_prompt(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        ruff = provider(api, "ruff", {CodeActions: (FIX, SORT), RunCodeAction: APPLIED})
        assert await api.commands.run(lang_action_pick.with_args(title="Sort imports"), unattended=True) == "applied"
        assert await api.commands.run(lang_action_pick.with_args(kind="quickfix"), unattended=True) == "applied"
        assert [r.action for r in ruff.asked_of(RunCodeAction)] == [SORT, FIX]
        rows = await api.commands.run(lang_action_pick, unattended=True)  # several: listed for the caller to choose
        assert [r["title"] for r in rows] == ["Remove unused import", "Sort imports"]
        assert rows[0]["provider"] == "ruff"


@async_test
async def test_run_outlasts_providers_timeout(tmp_path: Path) -> None:
    """Running an action may edit many files: it gets longer than ``providers.timeout``."""
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "ruff", {CodeActions: (FIX,), RunCodeAction: Slow(0.1, APPLIED)})
        api.values.set(PROVIDERS_TIMEOUT, 0.05)
        assert await api.commands.run(lang_action_pick.with_args(title=FIX.title), unattended=True) == "applied"


@async_test
async def test_diagnostic_data_given_back(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        lint = linter(api, diag(0, 7, "unused os", data={"fix": 1}))
        lint.changed()
        await refreshed(api, b)
        ruff = provider(api, "ruff", {CodeActions: (FIX,), RunCodeAction: APPLIED})
        v.select(v.selections.cursor(Position(0, 8)))
        await api.commands.run(lang_action_pick.with_args(title=FIX.title), unattended=True)
        [asked] = ruff.asked_of(CodeActions)
        assert [d.data for d in asked.diagnostics] == [{"fix": 1}]


@async_test
async def test_none_offered_says_why(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "ruff", {CodeActions: (SORT,)})
        row = await api.commands.run(lang_action_pick.with_args(kind="quickfix"), unattended=True)
        assert row["found"] == [] and row["why"] == "No quickfix code action found (asked ruff)"
