"""The ``Annotations`` service: placing (all or nothing), resolving each
selector kind, the file policy, following edits, visibility, ending an
Origin and the events it emits."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent_sessions import SessionId
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.annotations.interfaces import AGENT_FILES, FileScope
from kelpye_core_plugins.annotations.interfaces.service import (
    AnnotationsChanged,
    Origin,
    Resolved,
    Stale,
    StaleReason,
    Unresolvable,
)
from kelpye_core_plugins.lang.interfaces.requests import Symbol, SymbolKind, Symbols
from tests.unit.fakes.providers import FakeProvider
from tests.unit.interfaces.harness import async_test, edit, logged
from tests.unit.kelpye_core_plugins.annotations.helpers import ORIGIN, OTHER_ORIGIN, env, note, quote


def rng(a: tuple[int, int], b: tuple[int, int]) -> Range:
    return Range(Position(*a), Position(*b))


# --- placing ----------------------------------------------------------------------------


@async_test
async def test_add_places_and_reports_where(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [p] = await e.add(note(label="ret"))
        assert isinstance(p.resolution, Resolved) and p.resolution.buffer == e.buffer.id
        assert p.resolution.range == rng((1, 4), (1, 12)) and p.origin == ORIGIN
        assert e.annotations.get(p.id) == p
        [changed] = logged(e.api, AnnotationsChanged)
        assert changed.event.key == ORIGIN.key and changed.event.added == (p.id,)


@async_test
async def test_add_is_all_or_nothing_and_names_every_failure(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        with pytest.raises(Unresolvable) as err:
            await e.add(note(), note(quote("nowhere")), note(quote("x", path="../out.py")))
        assert [i for i, _ in err.value.failures] == [1, 2]
        assert [s.reason for _, s in err.value.failures] == [StaleReason.NOT_FOUND, StaleReason.REFUSED]
        assert "[1] not-found" in str(err.value) and "[2] refused" in str(err.value)
        assert not e.annotations.placed() and not logged(e.api, AnnotationsChanged)


@async_test
async def test_a_failed_add_closes_the_buffers_it_opened(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        before = {b.id for b in e.api.buffers.all()}
        with pytest.raises(Unresolvable):
            await e.add(note(quote("two", path="other.txt")), note(quote("nowhere")))
        assert {b.id for b in e.api.buffers.all()} == before


@async_test
async def test_selector_kinds_resolve(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        placed = await e.add(
            note({"kind": "range", "start_line": 2, "path": "m.py"}),
            note({"kind": "range", "start_line": 1, "end_line": 2, "start_col": 5, "end_col": 5, "buffer": "m.py"}),
            note({"kind": "file", "path": "other.txt"}),
            note({"kind": "directory", "path": "pkg"}),
        )
        ranges = [p.resolution.range for p in placed]
        assert ranges[0] == rng((1, 0), (1, 12))
        assert ranges[1] == rng((0, 4), (1, 5))
        assert ranges[2] == rng((0, 0), (0, 3))
        assert ranges[3] is None and placed[3].resolution.location is not None
        assert placed[3].resolution.location.path == e.root / "pkg"


@async_test
async def test_an_ambiguous_quote_says_how_many_and_a_prefix_settles_it(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        with pytest.raises(Unresolvable) as err:
            await e.add(note(quote("return")))
        [(_, stale)] = err.value.failures
        assert stale.reason is StaleReason.AMBIGUOUS and "2 places" in stale.detail
        [p] = await e.add(note(quote("return", suffix=" 1")))
        assert p.resolution.range == rng((6, 8), (6, 14))


def symbols(api: UserApi) -> FakeProvider:
    tree = (
        Symbol(name="f", kind=SymbolKind.FUNCTION, range=rng((0, 0), (1, 12)), name_range=rng((0, 4), (0, 5))),
        Symbol(name="A", kind=SymbolKind.CLASS, range=rng((4, 0), (6, 16)), name_range=rng((4, 6), (4, 7)),
               children=(Symbol(name="g", kind=SymbolKind.METHOD, range=rng((5, 4), (6, 16)),
                                name_range=rng((5, 8), (5, 9))),)),
    )
    return FakeProvider(api, "t-symbols", {Symbols: tree})


@async_test
async def test_symbols_resolve_by_dotted_name_or_suggest_nearby(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        symbols(e.api)
        a, g = await e.add(note({"kind": "symbol", "symbol": "A", "path": "m.py"}),
                           note({"kind": "symbol", "symbol": "g", "path": "m.py"}))
        assert a.resolution.range == rng((4, 0), (6, 16)) and g.resolution.range == rng((5, 4), (6, 16))
        with pytest.raises(Unresolvable) as err:
            await e.add(note({"kind": "symbol", "symbol": "A.h", "path": "m.py"}))
        [(_, stale)] = err.value.failures
        assert stale.reason is StaleReason.NOT_FOUND and "nearby: A.g" in stale.detail


@async_test
async def test_a_symbol_with_no_provider_is_no_provider(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        with pytest.raises(Unresolvable) as err:
            await e.add(note({"kind": "symbol", "symbol": "f", "path": "other.txt"}))
        assert err.value.failures[0][1].reason is StaleReason.NO_PROVIDER


# --- the file policy ----------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("path", ["../x.py", "pkg/../../x.py", "/etc/passwd", "link/secret.txt"])
@async_test
async def test_paths_outside_the_workspace_are_refused_without_opening(tmp_path: Path, path: str) -> None:
    (tmp_path / "secret.txt").write_text("secret")
    async with env(tmp_path) as e:
        (e.root / "link").symlink_to(tmp_path)
        before = len(e.api.buffers.all())
        with pytest.raises(Unresolvable) as err:
            await e.add(note({"kind": "file", "path": path}))
        assert err.value.failures[0][1].reason is StaleReason.REFUSED
        assert len(e.api.buffers.all()) == before


@pytest.mark.security
@async_test
async def test_open_buffers_scope_refuses_unopened_files(tmp_path: Path) -> None:
    def scope(api: UserApi) -> None:
        api.values.set(AGENT_FILES, FileScope.OPEN_BUFFERS)

    async with env(tmp_path, scope) as e:
        with pytest.raises(Unresolvable) as err:
            await e.add(note(quote("two", path="other.txt")))
        assert err.value.failures[0][1].reason is StaleReason.REFUSED
        assert (await e.add(note()))[0].resolution.buffer == e.buffer.id


@pytest.mark.security
@async_test
async def test_agent_files_is_the_users_alone(tmp_path: Path) -> None:
    async with env(tmp_path, settings_toml='[annotations]\nagent_files = "open-buffers"\n') as e:
        assert e.api.settings.get(AGENT_FILES) is FileScope.WORKSPACE


@pytest.mark.security
@async_test
async def test_prompt_buffers_are_never_annotated(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        task = asyncio.create_task(e.api.active_client().prompt.read_text("t: "))  # type: ignore[union-attr]
        await asyncio.sleep(0.05)
        prompt = e.api.active_client().prompt.active  # type: ignore[union-attr]
        assert prompt is not None
        with pytest.raises(Unresolvable) as err:
            await e.add(note({"kind": "range", "start_line": 1, "buffer": prompt.view.buffer.name}))
        assert err.value.failures[0][1].reason is StaleReason.REFUSED
        task.cancel()


# --- following edits ---------------------------------------------------------------------


@async_test
async def test_annotations_follow_edits(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [p] = await e.add()
        edit(e.buffer, Position(0, 0), "# top\n")
        now = e.annotations.get(p.id)
        assert now is not None and now.resolution.range == rng((2, 4), (2, 12))


@async_test
async def test_an_edited_away_quote_goes_stale_and_comes_back(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [p] = await e.add()
        line = e.buffer.text.line(1)
        e.buffer.apply([_replace(1, line, "    return y")])
        await asyncio.sleep(0.2)
        now = e.annotations.get(p.id)
        assert now is not None and isinstance(now.resolution, Stale)
        assert now.resolution.reason is StaleReason.CHANGED
        e.buffer.apply([_replace(1, e.buffer.text.line(1), "    return x")])
        await asyncio.sleep(0.2)
        assert isinstance(e.annotations.get(p.id).resolution, Resolved)  # type: ignore[union-attr]


def _replace(line: int, old: str, new: str):  # noqa: ANN202
    from kelpye.interfaces.text.text import TextEdit

    return TextEdit(rng((line, 0), (line, len(old))), new)


@async_test
async def test_closing_the_buffer_makes_it_stale_and_reopening_restores_it(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [p] = await e.add(note(quote("two", path="other.txt")))
        b = e.api.buffers.get(p.resolution.buffer)  # type: ignore[arg-type]
        assert b is not None
        location = b.location
        e.api.buffers.close(b)
        await asyncio.sleep(0.05)
        assert e.annotations.get(p.id).resolution.reason is StaleReason.CLOSED  # type: ignore[union-attr]
        assert location is not None
        await e.api.buffers.open(location)
        await asyncio.sleep(0.2)
        assert isinstance(e.annotations.get(p.id).resolution, Resolved)  # type: ignore[union-attr]


# --- origins -------------------------------------------------------------------------------


@async_test
async def test_remove_touches_only_that_owner(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        [mine] = await e.add()
        [theirs] = await e.add(origin=OTHER_ORIGIN)
        assert e.annotations.remove(ORIGIN.owner, [theirs.id]) == ()
        assert e.annotations.remove(ORIGIN.owner) == (mine.id,)
        assert [p.id for p in e.annotations.placed()] == [theirs.id]
        assert logged(e.api, AnnotationsChanged)[-1].event.removed == (mine.id,)


@async_test
async def test_annotations_stay_one_sessions_over_a_stop_and_resume(tmp_path: Path) -> None:
    first, second = Origin("core:agent-1", "agent:a#1", session=SessionId("s1")), Origin("core:agent-2", "agent:a#2", session=SessionId("s1"))
    assert first.key == second.key == "s1" and ORIGIN.key == ORIGIN.owner
    async with env(tmp_path) as e:
        [a] = await e.add(origin=first)
        [b] = await e.add(note(quote("def f")), origin=second)
        [state] = e.annotations.origins()
        assert state.count == 2 and state.origin == second  # labelled as when it was last live
        assert {p.id for p in e.annotations.placed(key="s1")} == {a.id, b.id}
        assert e.annotations.remove(second.owner) == ()  # an owner isn't its session's key
        e.annotations.end("s1")
        assert e.annotations.origins()[0].ended
        assert set(e.annotations.remove("s1")) == {a.id, b.id}


@async_test
async def test_hiding_ending_and_showing_again(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add()
        e.annotations.set_visible(ORIGIN.owner, False)
        [state] = e.annotations.origins()
        assert not state.visible and state.count == 1
        e.annotations.set_visible(ORIGIN.owner, True)
        e.annotations.end(ORIGIN.owner)
        [state] = e.annotations.origins()
        assert state.ended and not state.visible
        e.annotations.set_visible(ORIGIN.owner, True)
        assert e.annotations.origins()[0].visible


@async_test
async def test_placed_filters_by_buffer_and_range(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        a, b = await e.add(note(), note(quote("class A")))
        assert {p.id for p in e.annotations.placed(buffer=e.buffer)} == {a.id, b.id}
        assert [p.id for p in e.annotations.placed(within=rng((4, 0), (5, 0)), buffer=e.buffer)] == [b.id]
