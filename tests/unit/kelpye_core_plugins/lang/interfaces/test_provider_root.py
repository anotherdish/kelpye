"""``provider_root`` (lang/interfaces/edits.py): the root a Provider's
Workspace Edits for a Buffer are confined to.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.provider import Request
from kelpye_core_plugins.lang.interfaces.edits import provider_root
from kelpye_core_plugins.lang.interfaces.requests import Symbol, Symbols
from tests.unit.interfaces.harness import async_test, core, file, workspace

pytestmark = pytest.mark.security


async def nothing(_: Request[tuple[Symbol, ...]]) -> tuple[Symbol, ...] | None:
    return None


def at(path: Path) -> Location:
    return Location.parse(path.as_uri())


@async_test
async def test_directory_scope_root(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    async with core(attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "ws/pkg/sub/x.py"))
        ref = api.in_scope(at(ws / "pkg")).add_provider("lsp", Symbols.answered_by(nothing))
        assert provider_root(ref, b) == at(ws / "pkg")  # not the Workspace's root, nor the Buffer's directory


@async_test
async def test_falls_back_to_workspace_then_directory(tmp_path: Path) -> None:
    ws = workspace(tmp_path)
    async with core(attach=False) as (api, _):
        inside = await api.buffers.open(file(tmp_path, "ws/pkg/x.py"))
        outside = await api.buffers.open(file(tmp_path, "loose/y.py"))
        scratch = api.buffers.create("scratch")
        ref = api.add_provider("lsp", Symbols.answered_by(nothing))
        per_buffer = api.in_scope(inside).add_provider("near", Symbols.answered_by(nothing))
        assert inside.containing_workspace is not None and outside.containing_workspace is None
        assert provider_root(ref, inside) == at(ws)
        assert provider_root(per_buffer, inside) == at(ws)
        assert provider_root(ref, outside) == at(tmp_path / "loose")
        assert provider_root(ref, scratch) == scratch.directory
