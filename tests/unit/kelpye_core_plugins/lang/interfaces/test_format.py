"""``lang-format`` and format on save: the first Provider's edits, with
the indentation of ``editing.indent_unit``; on save only where
``lang.format_on_save`` is set (never by an untrusted directory), and a
failing Provider never stops the save."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.core_settings import PROVIDERS_ORDER, PROVIDERS_TIMEOUT
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye_core_plugins.editing.interfaces import INDENT_UNIT
from kelpye_core_plugins.lang.interfaces import FORMAT_ON_SAVE
from kelpye_core_plugins.lang.interfaces.commands import lang_format
from kelpye_core_plugins.lang.interfaces.requests import Format, FormatOptions
from tests.unit.fakes.providers import Raise, Slow
from tests.unit.interfaces.harness import async_test, core, file, workspace
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import notified, provider, setup, shown_file

TEXT = "x=1\ny=2\n"


def indented(api: UserApi) -> None:
    setup(api)
    api.declare_setting(INDENT_UNIT)  # editing's, as the editing Plugin declares it
    api.values.set(INDENT_UNIT, "  ")


def spaced(req: Format) -> tuple[TextEdit, ...]:
    """Put spaces around each bare ``=`` in the asked range's lines (all without one)."""
    text = req.buffer.text
    lines = range(req.range.start.line, req.range.end.line + 1) if req.range else range(text.line_count)
    return tuple(TextEdit(Range(Position(i, j), Position(i, j + 1)), " = ") for i in lines
                 if (j := text.line(i).find("=")) > 0 and text.line(i)[j - 1] != " ")


@async_test
async def test_first_answer_applied(tmp_path: Path) -> None:
    async with core(indented) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        first = provider(api, "ruff", {Format: spaced})
        provider(api, "black", {Format: (TextEdit(Range(Position(0, 0), Position(0, 0)), "# black\n"),)})
        api.values.set(PROVIDERS_ORDER, ("ruff", "black"))
        await api.commands.run(lang_format)
        assert str(b.text) == "x = 1\ny = 2\n"
        [req] = first.asked_of(Format)
        assert req.range is None and req.options == FormatOptions(tab_size=2, insert_spaces=True)


@async_test
async def test_visual_range(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        p = provider(api, "ruff", {Format: spaced})
        v.select(SelectionSet.of([Selection(Position(1, 0), Position(1, 3))]))
        await api.commands.run(lang_format)
        assert str(b.text) == "x=1\ny = 2\n"
        assert p.asked_of(Format)[0].range == Range(Position(1, 0), Position(1, 3))
        assert p.asked_of(Format)[0].options == FormatOptions(tab_size=4, insert_spaces=True)


@async_test
async def test_on_save_off_by_default(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        p = provider(api, "ruff", {Format: spaced})
        await api.buffers.save(b)
        assert p.asked == [] and (tmp_path / "m.py").read_text() == TEXT


@async_test
async def test_on_save_formats(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        provider(api, "ruff", {Format: spaced})
        api.values.set(FORMAT_ON_SAVE, True)
        await api.buffers.save(b)
        assert (tmp_path / "m.py").read_text() == "x = 1\ny = 2\n" and not b.modified


@pytest.mark.parametrize("reply", [Raise(), Slow(5)])
@async_test
async def test_timeout_or_error_warns_save_proceeds(tmp_path: Path, reply: object) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        provider(api, "ruff", {Format: reply})
        api.values.set(FORMAT_ON_SAVE, True)
        api.values.set(PROVIDERS_TIMEOUT, 0.05)
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "z=0\n")])
        await api.buffers.save(b)
        assert (tmp_path / "m.py").read_text() == "z=0\n" + TEXT  # saved, unformatted
        [warning] = [t for t in notified(api, Level.WARNING) if "unformatted" in t]
        assert "ruff" in warning and ("timeout" in warning or "error" in warning)


@pytest.mark.security
@async_test
async def test_untrusted_workspace_cannot_enable(tmp_path: Path) -> None:
    root = workspace(tmp_path, '"lang.format_on_save" = true\n')
    async with core(setup) as (api, _):
        b = await api.buffers.open(file(root, "m.py", TEXT))
        p = provider(api, "ruff", {Format: spaced})
        await api.buffers.save(b)
        assert p.asked == [] and (root / "m.py").read_text() == TEXT
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)  # trusted, its Directory Config applies
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "\n")])
        await api.buffers.save(b)
        assert (root / "m.py").read_text() == "\nx = 1\ny = 2\n" and len(p.asked) == 1


@async_test
async def test_nothing_formats_says_why(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        api.values.set(PROVIDERS_TIMEOUT, 0.01)
        provider(api, "ruff", {Format: Raise()})
        provider(api, "black", {Format: Slow(1.0)})
        api.values.set(PROVIDERS_ORDER, ("ruff", "black"))
        await api.commands.run(lang_format)
        assert notified(api, Level.WARNING)[-1] == "No formatting: ruff failed; black timed out"
        row = await api.commands.run(lang_format, unattended=True)
        assert row["missed"] == [{"provider": "ruff", "miss": "error"}, {"provider": "black", "miss": "timeout"}]
