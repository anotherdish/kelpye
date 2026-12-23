"""Saving and replaying Walkthrough files (``annotations-walkthrough-save``/``-load``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kelpye_core_plugins.annotations.interfaces import SCHEMA_FILE, WALKTHROUGH, WALKTHROUGHS_DIR
from kelpye_core_plugins.annotations.interfaces.commands import (
    annotations_walkthrough_load,
    annotations_walkthrough_save,
)
from kelpye_core_plugins.annotations.interfaces.models import load_walkthrough, walkthrough_schema
from kelpye_core_plugins.annotations.interfaces.service import Resolved, Stale, StaleReason, WalkthroughControl
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client
from tests.unit.kelpye_core_plugins.annotations.helpers import ORIGIN, Env, draft, env, note, quote


async def started(e: Env) -> None:
    await e.walkthroughs.start(ORIGIN, draft(note(quote("def f"), label="f"), note(quote("class A")),
                                             note(quote("def g"))), client=client(e.api), view=e.view)


@async_test
async def test_save_writes_the_file_and_its_schema(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await started(e)
        path = await e.api.commands.run(annotations_walkthrough_save.with_args(name="tour"))
        saved = e.root / WALKTHROUGHS_DIR / "tour.json"
        assert path == str(saved)
        raw = json.loads(saved.read_text())
        assert raw["$schema"] == "./walkthrough.schema.json" and raw["agent"] == ORIGIN.label
        assert len(raw["steps"]) == 3 and raw["steps"][0]["label"] == "f"
        assert json.loads((saved.parent / SCHEMA_FILE).read_text()) == walkthrough_schema()
        assert load_walkthrough(saved.read_bytes()).draft().title == "Tour"


@pytest.mark.parametrize("name", ["../x", "a/b", ".hidden", "", "x" * 49])
@async_test
async def test_save_refuses_bad_names(tmp_path: Path, name: str) -> None:
    async with env(tmp_path) as e:
        await started(e)
        with pytest.raises(ValueError, match="name"):
            await e.api.commands.run(annotations_walkthrough_save.with_args(name=name))
        assert not (e.root / WALKTHROUGHS_DIR / "x.json").exists()


@async_test
async def test_load_replays_and_marks_what_moved_on_stale(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await started(e)
        await e.api.commands.run(annotations_walkthrough_save.with_args(name="tour"))
        e.api.service(WalkthroughControl, at=WALKTHROUGH).quit()
        e.buffer.apply([_rename_g(e)])
        run = await e.api.commands.run(annotations_walkthrough_load.with_args(path="tour"))
        state = e.api.service(WalkthroughControl, at=WALKTHROUGH).state
        assert state.id == run and state.origin.label == "walkthrough:tour" and state.file is not None
        kinds = [type(p.resolution) for p in state.steps]
        assert kinds == [Resolved, Resolved, Stale]
        assert state.steps[2].resolution.reason is StaleReason.NOT_FOUND
        assert "(stale: not-found)" in str(next(
            v for v in client(e.api).layout.views() if v.buffer.name.startswith("*walkthrough*")).buffer.text)


def _rename_g(e: Env):  # noqa: ANN202
    from kelpye.interfaces.text.text import Position, Range, TextEdit

    line = e.buffer.text.line(5)
    col = line.index("g")
    return TextEdit(Range(Position(5, col), Position(5, col + 1)), "h")


@async_test
async def test_a_replayed_terminal_step_is_stale(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        directory = e.root / WALKTHROUGHS_DIR
        directory.mkdir(parents=True)
        (directory / "term.json").write_text(json.dumps({
            "$schema": "./walkthrough.schema.json", "schema_version": 1, "created": "2026-01-01T00:00:00Z",
            "agent": "agent:x#1", "title": "T",
            "steps": [{"selector": {"kind": "terminal-command", "command": 4}, "body": "ran"},
                      {"selector": {"kind": "quote", "exact": "def f", "path": "m.py"}, "body": "f"}]}))
        await e.api.commands.run(annotations_walkthrough_load.with_args(path="term"))
        state = e.api.service(WalkthroughControl, at=WALKTHROUGH).state
        assert state.steps[0].resolution.reason is StaleReason.REPLAYED  # type: ignore[union-attr]
        assert isinstance(state.steps[1].resolution, Resolved)


@pytest.mark.security
@pytest.mark.parametrize("path, why", [("../escape.json", "'..'"), ("missing", "FileNotFound|No such")])
@async_test
async def test_load_refusals(tmp_path: Path, path: str, why: str) -> None:
    async with env(tmp_path) as e:
        with pytest.raises((ValueError, OSError), match=why):
            await e.api.commands.run(annotations_walkthrough_load.with_args(path=path))


@async_test
async def test_load_refuses_an_invalid_file(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        directory = e.root / WALKTHROUGHS_DIR
        directory.mkdir(parents=True)
        (directory / "bad.json").write_text('{"schema_version": 1}')
        with pytest.raises(ValueError, match="invalid Walkthrough"):
            await e.api.commands.run(annotations_walkthrough_load.with_args(path="bad"))
