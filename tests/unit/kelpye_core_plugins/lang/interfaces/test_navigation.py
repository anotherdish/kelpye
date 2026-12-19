"""Go to definition and its kin, and the locations and symbols pickers:
answers from every Provider, deduplicated, one jumped to, several picked
from, each naming its Provider."""

from __future__ import annotations

import asyncio
from pathlib import Path

from kelpye.interfaces.core_settings import PROVIDERS_ORDER
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins import starter
from kelpye_core_plugins.lang.interfaces import (
    DEFINITION,
    REFERENCES_PICKER,
    SYMBOLS_PICKER,
    WORKSPACE_SYMBOLS_PICKER,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeLocation,
    Definition,
    References,
    Symbol,
    SymbolKind,
    Symbols,
    WorkspaceSymbol,
    WorkspaceSymbols,
)
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    at,
    cursor,
    here,
    loc,
    provider,
    rng,
    setup,
    shown_file,
)

TEXT = "import os\n\ndef main():\n    return helper()\n\ndef helper():\n    return 1\n"


def other(base: Location, name: str) -> Location:
    return Location(base.host, base.path.with_name(name))


@async_test
async def test_single_jumps(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        target = other(at(b), "lib.py")
        (tmp_path / "lib.py").write_text("x = 1\ny = 2\ndef helper(): ...\n")
        provider(api, "py", {Definition: (CodeLocation(target, rng(2, 4)),)})
        cursor(v, 3, 12)
        await api.commands.run(DEFINITION)
        assert v.buffer.location == target and here(v) == (2, 4)


@async_test
async def test_dedup_then_picker_labelled(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        a = provider(api, "alpha", {Definition: (loc(at(b), 5, 4), loc(at(b), 2, 4))})
        provider(api, "beta", {Definition: (loc(at(b), 5, 4), loc(at(b), 6, 4))}, label="Agent")
        api.values.set(PROVIDERS_ORDER, ("alpha", "beta"))  # alpha's (5, 4) is kept
        run = asyncio.create_task(api.commands.run(DEFINITION))
        await until(lambda: client(api).prompt.active is not None and len(client(api).prompt.active.candidates) == 3)
        active = client(api).prompt.active
        assert active is not None
        rows = sorted((c.label, c.detail) for c in active.candidates)
        assert rows == [("m.py:3: def main():", "[alpha]"), ("m.py:6: def helper():", "[alpha]"),
                        ("m.py:7: return 1", "[beta (Agent)]")]
        assert len(a.asked) == 1  # the picker used what the command found
        client(api).prompt.select(next(i for i, c in enumerate(active.candidates) if c.label.startswith("m.py:7")))
        client(api).prompt.accept()
        await run
        assert here(v) == (6, 4)


@async_test
async def test_jump_recorded(tmp_path: Path) -> None:
    async with core(starter.activate) as (api, d):
        assert d is not None
        b, v = await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Definition: (loc(at(b), 5, 4),)})
        cursor(v, 3, 12)
        await d.press("g d")
        assert here(v) == (5, 4)
        await d.press("C-o")
        assert here(v) == (3, 12)


@async_test
async def test_references_unattended_rows(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        p = provider(api, "py", {References: (loc(at(b), 3, 11), loc(at(b), 5, 4))})
        cursor(v, 5, 5)
        rows = await api.commands.run(REFERENCES_PICKER, unattended=True)
        assert [(r["label"], r["detail"], r["line"], r["col"]) for r in rows] == [
            ("m.py:4: return helper()", "[py]", 4, 12), ("m.py:6: def helper():", "[py]", 6, 5)]
        [req] = p.asked_of(References)
        assert req.position == Position(5, 5) and req.include_declaration
        assert view(api) is v and here(v) == (5, 5)  # nothing opened or moved


@async_test
async def test_workspace_symbols_live_query(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)

        def symbols(req: WorkspaceSymbols) -> tuple[WorkspaceSymbol, ...]:
            return tuple(WorkspaceSymbol(name=n, kind=SymbolKind.FUNCTION, at=loc(at(b), line, 4), container="m")
                         for n, line in (("main", 2), ("helper", 5)) if req.query in n)

        p = provider(api, "py", {WorkspaceSymbols: symbols}, at=Location(at(b).host, tmp_path))
        rows = await api.commands.run(WORKSPACE_SYMBOLS_PICKER, query="help", unattended=True)
        assert [(r["label"], r["line"]) for r in rows] == [("m.helper", 6)]
        assert "[py]" in rows[0]["detail"]
        rows = await api.commands.run(WORKSPACE_SYMBOLS_PICKER, query="ma", unattended=True)
        assert [r["label"] for r in rows] == ["m.main"]
        assert [r.query for r in p.asked_of(WorkspaceSymbols)] == ["help", "ma"]
        assert p.asked_of(WorkspaceSymbols)[0].within == Location(at(b).host, tmp_path)


@async_test
async def test_symbols_flattened(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        method = Symbol(name="run", kind=SymbolKind.METHOD, range=rng(5, 0, 10), name_range=rng(5, 4, 10))
        cls = Symbol(name="Main", kind=SymbolKind.CLASS, range=rng(2, 0, 10, 6), name_range=rng(2, 4, 8),
                     children=(method,))
        provider(api, "py", {Symbols: (cls,)})
        rows = await api.commands.run(SYMBOLS_PICKER, unattended=True)
        assert [(r["label"], r["line"], r["col"]) for r in rows] == [("Main", 3, 5), ("Main.run", 6, 5)]
        assert rows[1]["detail"] == "method [py]"
