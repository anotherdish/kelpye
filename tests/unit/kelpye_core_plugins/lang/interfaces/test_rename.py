"""``lang-rename``: the prompt starts from what PrepareRename says is
renamed, the rename is asked of that Provider, and its edit is applied
confined to the Provider's root."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from kelpye.interfaces.core_settings import PROVIDERS_ORDER, PROVIDERS_TIMEOUT
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import ActivePrompt
from kelpye_core_plugins.lang.interfaces.commands import lang_rename
from kelpye_core_plugins.lang.interfaces.edits import TextFileEdit, WorkspaceEdit
from kelpye_core_plugins.lang.interfaces.requests import PrepareRename, Rename, RenameTarget
from tests.unit.fakes.providers import Slow
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    at,
    cursor,
    notified,
    provider,
    rng,
    setup,
    shown_file,
)

TEXT = "def helper():\n    return helper\n"
NAME = rng(0, 4, 10)


def renaming(location: Location, *, version_offset: int = 0) -> Any:
    """A Reply: rename the two ``helper``s of ``TEXT`` in ``location``."""

    def answer(req: Rename) -> WorkspaceEdit:
        edits = (TextEdit(NAME, req.new_name), TextEdit(rng(1, 11, 17), req.new_name))
        return WorkspaceEdit((TextFileEdit(location=location, version=req.version + version_offset, edits=edits),))

    return answer


async def prompted(api: UserApi) -> tuple[asyncio.Task[Any], ActivePrompt]:
    task = asyncio.create_task(api.commands.run(lang_rename))
    await until(lambda: task.done() or client(api).prompt.active is not None)
    if task.done():
        task.result()
    active = client(api).prompt.active
    assert active is not None
    return task, active


def answer(active: ActivePrompt, text: str) -> None:
    b = active.view.buffer
    end = Position(0, len(b.text.line(0)))
    b.apply([TextEdit(Range(Position(0, 0), end), text)])
    active.view.select(active.view.selections.cursor(Position(0, len(text))))


async def renamed(api: UserApi, b: Buffer, text: str) -> None:
    await until(lambda: str(b.text) == text)


@async_test
async def test_placeholder_prefilled(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {PrepareRename: RenameTarget(NAME, "helper")})
        cursor(v, 1, 13)  # on the second helper; the Provider says what is renamed
        task, active = await prompted(api)
        assert active.label == "Rename helper to: " and str(active.view.buffer.text) == "helper"
        client(api).prompt.cancel()
        await task
        assert str(b.text) == TEXT


@async_test
async def test_rename_asked_of_preparer(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        other = provider(api, "other", {Rename: renaming(at(b))})
        py = provider(api, "py", {PrepareRename: RenameTarget(NAME, "helper"), Rename: renaming(at(b))})
        api.values.set(PROVIDERS_ORDER, ("other", "py"))  # other would be asked first
        task, active = await prompted(api)
        answer(active, "assist")
        client(api).prompt.accept()
        assert await asyncio.wait_for(task, 5) == "applied"
        assert str(b.text) == "def assist():\n    return assist\n"
        assert [r.new_name for r in py.asked_of(Rename)] == ["assist"] and other.asked_of(Rename) == []


@async_test
async def test_word_at_point_without_preparer(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Rename: renaming(at(b))})
        cursor(v, 1, 13)
        task, active = await prompted(api)
        assert str(active.view.buffer.text) == "helper"
        answer(active, "aid")
        client(api).prompt.accept()
        assert await asyncio.wait_for(task, 5) == "applied"
        assert str(b.text) == "def aid():\n    return aid\n"


@async_test
async def test_root_is_provider_root(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        sub = tmp_path / "pkg"
        sub.mkdir()
        b, _v = await shown_file(api, tmp_path, TEXT, name="pkg/m.py")
        (tmp_path / "out.py").write_text(TEXT)
        outside = Location(at(b).host, tmp_path / "out.py")
        provider(api, "py", {Rename: renaming(outside)}, at=Location(at(b).host, sub))
        assert await api.commands.run(lang_rename.with_args(new_name="x")) == "refused"
        assert (tmp_path / "out.py").read_text() == TEXT
        assert any("refused" in t for t in notified(api, Level.WARNING))


@async_test
async def test_explicit_name_skips_prompt(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        py = provider(api, "py", {PrepareRename: RenameTarget(NAME, "helper"), Rename: renaming(at(b))})
        assert await api.commands.run(lang_rename.with_args(new_name="aid"), unattended=True) == "applied"
        assert str(b.text) == "def aid():\n    return aid\n"
        assert py.asked_of(PrepareRename) == []


@async_test
async def test_refused_warns(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        p = provider(api, "py", {Rename: renaming(at(b), version_offset=-1)})  # made against an older text
        assert await api.commands.run(lang_rename.with_args(new_name="aid")) == "refused"
        assert str(b.text) == TEXT
        assert any("refused" in t for t in notified(api, Level.WARNING))
        p.set(Rename, None)
        assert await api.commands.run(lang_rename.with_args(new_name="aid")) is None
        assert "No rename of def found (asked py)" in notified(api, Level.WARNING)


@async_test
async def test_rename_outlasts_providers_timeout(tmp_path: Path) -> None:
    """A rename may search the whole project: it gets longer than ``providers.timeout``."""
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        api.values.set(PROVIDERS_TIMEOUT, 0.01)
        provider(api, "py", {Rename: Slow(0.1, renaming(at(b)))})
        assert await api.commands.run(lang_rename.with_args(new_name="aid"), unattended=True) == "applied"
        b, _v = await shown_file(api, tmp_path, TEXT, name="n.py")
        provider(api, "pre", {PrepareRename: RenameTarget(NAME, "helper"), Rename: Slow(0.1, renaming(at(b)))})
        api.values.set(PROVIDERS_ORDER, ("pre",))
        task, active = await prompted(api)
        answer(active, "assist")
        client(api).prompt.accept()
        assert await asyncio.wait_for(task, 5) == "applied"
