"""Go to definition and its kin, and the locations and symbols pickers:
answers from every Provider, deduplicated, one jumped to, several picked
from, each naming its Provider. Finding none says why: who was asked, who
timed out or failed, and the gaps Providers report (``ProviderGaps``)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import PROVIDERS_ORDER, PROVIDERS_TIMEOUT
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import WorkspaceReasonKind
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.lang.interfaces.commands import (
    lang_definition_goto,
    lang_references_pick,
    lang_symbols_pick,
    lang_workspace_symbols_pick,
)
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeLocation,
    Definition,
    Gap,
    ProviderGaps,
    References,
    Symbol,
    SymbolKind,
    Symbols,
    WorkspaceSymbol,
    WorkspaceSymbols,
)
from tests import own_init
from tests.unit.fakes.providers import Raise, Reply, Slow
from tests.unit.interfaces.harness import async_test, core, file, view, workspace
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import (
    at,
    cursor,
    here,
    loc,
    notified,
    project,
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
        await api.commands.run(lang_definition_goto)
        assert v.buffer.location == target and here(v) == (2, 4)


@async_test
async def test_jumping_into_a_file_in_no_workspace_adopts_the_source_files(tmp_path: Path) -> None:
    async with core(own_init.activate) as (api, d):
        assert d is not None
        b, v = await shown_file(api, workspace(tmp_path), TEXT)
        lib = tmp_path / "site" / "lib.py"
        lib.parent.mkdir()
        lib.write_text("def helper(): ...\n")
        target = Location(at(b).host, at(b).path.parents[2] / "site" / "lib.py")
        provider(api, "py", {Definition: (CodeLocation(target, rng(0, 4)),)})
        cursor(v, 3, 12)
        await d.press("g d")
        assert v.buffer.location == target
        source, w = b.workspace_binding, v.buffer.workspace_binding
        assert source is not None and w is not None
        assert (w.kind, w.workspace, w.via, w.referrer) == (WorkspaceReasonKind.ADOPTED, source.workspace,
                                                            b.directory, at(b))


@async_test
async def test_a_picked_location_in_no_workspace_adopts_the_source_files(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, workspace(tmp_path), TEXT)
        first, second = (file(tmp_path, f"site/{n}.py", "x = 1\n") for n in ("one", "two"))
        provider(api, "py", {Definition: (CodeLocation(first, rng(0, 0)), CodeLocation(second, rng(0, 0)))})
        run = asyncio.create_task(api.commands.run(lang_definition_goto))
        await until(lambda: client(api).prompt.active is not None and len(client(api).prompt.active.candidates) == 2)
        active = client(api).prompt.active
        assert active is not None
        client(api).prompt.select(next(i for i, c in enumerate(active.candidates) if "two.py" in c.label))
        client(api).prompt.accept()
        await run
        w = v.buffer.workspace_binding
        assert v.buffer.location == second and w is not None
        assert (w.kind, w.referrer) == (WorkspaceReasonKind.ADOPTED, at(b))


@async_test
async def test_dedup_then_picker_labelled(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, project(tmp_path), TEXT)
        a = provider(api, "alpha", {Definition: (loc(at(b), 5, 4), loc(at(b), 2, 4))})
        provider(api, "beta", {Definition: (loc(at(b), 5, 4), loc(at(b), 6, 4))}, label="Agent")
        api.values.set(PROVIDERS_ORDER, ("alpha", "beta"))  # alpha's (5, 4) is kept
        run = asyncio.create_task(api.commands.run(lang_definition_goto))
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
    async with core(own_init.activate) as (api, d):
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
        b, v = await shown_file(api, project(tmp_path), TEXT)
        p = provider(api, "py", {References: (loc(at(b), 3, 11), loc(at(b), 5, 4))})
        cursor(v, 5, 5)
        rows = await api.commands.run(lang_references_pick, unattended=True)
        assert [(r["label"], r["detail"], r["line"], r["col"]) for r in rows] == [
            ("m.py:4: return helper()", "[py]", 4, 12), ("m.py:6: def helper():", "[py]", 6, 5)]
        [req] = p.asked_of(References)
        assert req.position == Position(5, 5) and req.include_declaration
        assert view(api) is v and here(v) == (5, 5)  # nothing opened or moved


@async_test
async def test_workspace_symbols_live_query(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, project(tmp_path), TEXT)

        def symbols(req: WorkspaceSymbols) -> tuple[WorkspaceSymbol, ...]:
            return tuple(WorkspaceSymbol(name=n, kind=SymbolKind.FUNCTION, at=loc(at(b), line, 4), container="m")
                         for n, line in (("main", 2), ("helper", 5)) if req.query in n)

        p = provider(api, "py", {WorkspaceSymbols: symbols}, at=Location(at(b).host, tmp_path))
        rows = await api.commands.run(lang_workspace_symbols_pick.with_args(query="help"), unattended=True)
        assert [(r["label"], r["line"]) for r in rows] == [("m.helper", 6)]
        assert "[py]" in rows[0]["detail"]
        rows = await api.commands.run(lang_workspace_symbols_pick.with_args(query="ma"), unattended=True)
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
        rows = await api.commands.run(lang_symbols_pick, unattended=True)
        assert [(r["label"], r["line"], r["col"]) for r in rows] == [("Main", 3, 5), ("Main.run", 6, 5)]
        assert rows[1]["detail"] == "method [py]"


# --- finding none ---------------------------------------------------------------------

DECLINED = Gap("pyrefly", "isn't running for /ws: declined this session", ("workspace-trust", "lsp-start"))


@pytest.mark.parametrize(("reply", "gaps", "message"), [
    (None, None, "No definition found (asked py)"),
    (Raise(), None, "No definition: py failed"),
    (Slow(1.0), None, "No definition: py timed out"),
    (None, (DECLINED, Gap("py", "is stopped")),  # a gap of one that was asked isn't repeated
     ("No definition found (asked py); pyrefly isn't running for /ws: declined this session "
      "(try workspace-trust or lsp-start)")),
], ids=["asked", "failed", "timed-out", "gap"])
@async_test
async def test_none_found_says_why(tmp_path: Path, reply: Reply[Any], gaps: tuple[Gap, ...] | None,
                                   message: str) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        api.values.set(PROVIDERS_TIMEOUT, 0.05)
        provider(api, "py", {Definition: reply})
        reporter = provider(api, "lsp", {ProviderGaps: gaps})
        await api.commands.run(lang_definition_goto)
        assert notified(api)[-1] == message
        [asked] = reporter.asked_of(ProviderGaps)
        assert asked.request is Definition


@async_test
async def test_none_found_with_no_provider(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        await api.commands.run(lang_definition_goto)
        assert notified(api)[-1] == "No definition: no Provider answers definition here"


@async_test
async def test_found_asks_no_gaps(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, _v = await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {Definition: (loc(at(b), 5, 4),)})
        reporter = provider(api, "lsp", {ProviderGaps: (DECLINED,)})
        await api.commands.run(lang_definition_goto)
        assert reporter.asked == []


@async_test
async def test_unattended_none_found_returns_why(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        api.values.set(PROVIDERS_TIMEOUT, 0.05)
        provider(api, "py", {Definition: Slow(1.0)})
        provider(api, "lsp", {ProviderGaps: (DECLINED,)})
        assert await api.commands.run(lang_definition_goto, unattended=True) == {
            "found": [],
            "why": "No definition: py timed out; pyrefly isn't running for /ws: declined this session "
                   "(try workspace-trust or lsp-start)",
            "asked": [], "missed": [{"provider": "py", "miss": "timeout"}],
            "gaps": [{"provider": "pyrefly", "reason": DECLINED.reason, "hints": ["workspace-trust", "lsp-start"]}],
        }


@pytest.mark.parametrize("picker", [lang_references_pick.name, lang_symbols_pick.name])
@async_test
async def test_empty_picker_says_why(tmp_path: Path, picker: str) -> None:
    async with core(setup) as (api, _):
        await shown_file(api, tmp_path, TEXT)
        provider(api, "py", {References: None, Symbols: ()})
        what = "references" if picker == lang_references_pick.name else "symbols"
        row = await api.commands.run(picker, unattended=True)
        assert row["found"] == [] and row["why"] == f"No {what} found (asked py)"
        run = asyncio.create_task(api.commands.run(picker))
        await until(lambda: any(f"No {what} found (asked py)" in t for t in notified(api)))
        client(api).prompt.cancel()
        await run
