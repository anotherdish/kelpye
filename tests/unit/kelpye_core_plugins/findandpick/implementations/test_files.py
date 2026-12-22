"""``FileIndex``: listings with directories, kept and refreshed per root."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins import starter
from kelpye_core_plugins.findandpick.implementations import files as impl
from kelpye_core_plugins.findandpick.implementations.files import with_directories
from kelpye_core_plugins.findandpick.interfaces.files import FileIndex
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until


def test_directories_are_derived_and_the_shallowest_come_first() -> None:
    assert with_directories(["b/c/d.py", "a.py", "b/e.py"]) == ("a.py", "b/", "b/c/", "b/e.py", "b/c/d.py")


@async_test
async def test_lists_hidden_files_and_leaves_out_names_that_could_mislead(tmp_path: Path) -> None:
    for name in ("a.py", ".hidden", 'q"uote', "rtl\u202e.py"):
        (tmp_path / name).write_text("")
    async with core(starter.activate, attach=False) as (api, _):
        got = await api.service(FileIndex).files(Location.parse(str(tmp_path)))
        assert got.paths == (".hidden", "a.py") and got.complete


@async_test
async def test_an_old_listing_answers_while_it_is_refreshed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a.py").write_text("")
    root = Location.parse(str(tmp_path))
    async with core(starter.activate, attach=False) as (api, _):
        index = api.service(FileIndex)
        first = await index.files(root)
        (tmp_path / "b.py").write_text("")
        assert await index.files(root) is first
        monkeypatch.setattr(impl, "FRESH_SECONDS", -1.0)
        assert await index.files(root) is first
        await until(lambda: index.roots[root].listing is not first)  # type: ignore[attr-defined]
        assert (await index.files(root)).paths == ("a.py", "b.py")


@pytest.mark.security
@async_test
async def test_a_root_too_broad_is_refused() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        with pytest.raises(ValueError, match="broad"):
            await api.service(FileIndex).files(Location.parse("/"))
